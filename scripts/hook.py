#!/usr/bin/env python3
"""Unified, harness-aware Crenet Governance hook dispatcher.

All harness JSON configs (`.agents/hooks.json`, `.claude/settings.json`) point
directly to a symlink of this script with zero inline shell/Python loops or
per-check CLI flags. Harness detection, payload normalization, marker storage,
and git/diff helpers live centrally in `scripts/harness.py`.
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path
import subprocess
import sys
from typing import Any, Mapping

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

import check_assets  # noqa: E402
import code_validations  # noqa: E402
from harness import (  # noqa: E402, F401
    CLI_HOOK_EVENTS,
    CODE_EDIT_TOOLS,
    GitStatus,
    Harness,
    HookDecision,
    HookEvent,
    HookResponseKey,
    MARKER_ASSET_CORRUPT_KEY,
    MARKER_ASSET_VERIFY_KEY,
    MARKER_CODE_VIOLATIONS_KEY,
    MARKER_PROMPT_HINT_KEY,
    PayloadKey,
    STOP_REASON_NO_TOOL_CALL,
    clear_marker,
    compute_changed_lines_map,
    detect_event,
    detect_harness,
    extract_candidate_file,
    extract_tool_info,
    load_marker,
    marker_path,
    read_stdin_payload,
    resolve_workspace_root,
    run_git_cmd,
    save_marker,
)
from ledger import ASSET_EXTENSIONS, LedgerCorruptError, is_asset_provenance_enabled, verify_ledger  # noqa: E402

_marker_path = marker_path


def _format_combined_message(
    *,
    code_violations: list[code_validations.CodeViolation | dict[str, Any]] | None = None,
    asset_verify: dict[str, Any] | None = None,
    asset_corrupt_error: str | None = None,
    prompt_hint: str | None = None,
) -> str:
    parts: list[str] = []
    if code_violations:
        parts.append(code_validations.format_hook_violation_message(code_violations))
    if asset_corrupt_error:
        parts.append(
            f"[ASSET PROVENANCE ERROR] docs/assets_ledger.json is invalid: {asset_corrupt_error}. "
            "Run `scripts/ledger.py migrate` or fix the JSON schema immediately."
        )
    elif asset_verify and not asset_verify.get(check_assets.VERIFY_OK_KEY, True):
        parts.append(check_assets.format_violation_message(asset_verify, prompt_hint=prompt_hint))
    return " ".join(parts)


def validate_dirty_worktree(repo_root: Path) -> list[code_validations.CodeViolation]:
    """Validate modified, renamed, and untracked source files in 2 git calls total."""
    res = subprocess.run(
        ["git", "status", "--porcelain=v1", "-z", "-uall"],
        cwd=str(repo_root),
        capture_output=True,
        check=False,
    )
    if res.returncode != 0:
        return []
    head_ok = run_git_cmd(["rev-parse", "--verify", "HEAD"], repo_root).returncode == 0
    changed_map = compute_changed_lines_map(repo_root, cached=False) if head_ok else {}
    exts = code_validations.supported_extensions()
    violations: list[code_validations.CodeViolation] = []

    tokens = [tok.decode("utf-8", errors="surrogateescape") for tok in res.stdout.split(b"\x00")]
    i = 0
    while i < len(tokens):
        entry = tokens[i]
        i += 1
        if len(entry) < 4:
            continue
        xy = entry[:2]
        rel_path = entry[3:]
        if xy[0] in (GitStatus.RENAMED, GitStatus.COPIED) or xy[1] in (GitStatus.RENAMED, GitStatus.COPIED):
            if i < len(tokens):
                i += 1
        if GitStatus.DELETED in xy or Path(rel_path).suffix.lower() not in exts:
            continue
        full_path = repo_root / rel_path
        if not full_path.is_file() or full_path.is_symlink():
            continue
        content = code_validations.read_source_for_validation(full_path, rel_path, strict=False)
        if content is None:
            continue

        changed_lines: set[int] | None = None
        if head_ok and xy != GitStatus.UNTRACKED:
            if rel_path in changed_map:
                changed_lines = changed_map[rel_path]
                if not changed_lines:
                    continue
            elif GitStatus.RENAMED not in xy and GitStatus.COPIED not in xy:
                continue

        violations.extend(
            code_validations.validate_file_content(
                rel_path, content, repo_root=repo_root, changed_lines=changed_lines, strict=False
            )
        )
    return violations


def handle_post_tool_use(payload: dict[str, Any], repo_root: Path, *, harness: str) -> dict[str, Any]:
    """Run tool-routed code & asset validations after a tool call."""
    tool_name, tool_args = extract_tool_info(payload)
    is_code_edit = tool_name in CODE_EDIT_TOOLS

    code_rel_path: str | None = None
    code_violations: list[code_validations.CodeViolation] = []
    if is_code_edit:
        code_rel_path, code_violations = code_validations.validate_hook_target(payload, repo_root)

    should_check_assets = False
    if is_code_edit:
        raw_path = extract_candidate_file(payload)
        if raw_path and Path(raw_path).suffix.lower() in ASSET_EXTENSIONS:
            should_check_assets = True
    elif not check_assets.should_fast_skip(tool_name, tool_args):
        should_check_assets = True

    asset_verify: dict[str, Any] | None = None
    asset_corrupt_error: str | None = None
    prompt_hint: str | None = None
    if should_check_assets:
        try:
            if is_asset_provenance_enabled(repo_root):
                v = verify_ledger(repo_root)
                if not v[check_assets.VERIFY_OK_KEY]:
                    asset_verify = v
                    prompt_hint = check_assets.extract_prompt_hint(tool_name, tool_args)
        except LedgerCorruptError as exc:
            asset_corrupt_error = str(exc)

    if harness == Harness.CLAUDE:
        msg = _format_combined_message(
            code_violations=code_violations,
            asset_verify=asset_verify,
            asset_corrupt_error=asset_corrupt_error,
            prompt_hint=prompt_hint,
        )
        return {HookResponseKey.DECISION: HookDecision.BLOCK, HookResponseKey.REASON: msg} if msg else {}

    marker = marker_path(payload)
    data = load_marker(marker)
    by_file = data.get(MARKER_CODE_VIOLATIONS_KEY)
    if not isinstance(by_file, dict):
        by_file = {}

    if code_rel_path is not None:
        if code_violations:
            by_file[code_rel_path] = [v.to_dict() for v in code_violations]
        else:
            by_file.pop(code_rel_path, None)
    data[MARKER_CODE_VIOLATIONS_KEY] = by_file

    if asset_corrupt_error:
        data[MARKER_ASSET_CORRUPT_KEY] = asset_corrupt_error
        data.pop(MARKER_ASSET_VERIFY_KEY, None)
    elif asset_verify is not None:
        data[MARKER_ASSET_VERIFY_KEY] = asset_verify
        data[MARKER_PROMPT_HINT_KEY] = prompt_hint or data.get(MARKER_PROMPT_HINT_KEY)
        data.pop(MARKER_ASSET_CORRUPT_KEY, None)
    elif should_check_assets:
        data.pop(MARKER_ASSET_VERIFY_KEY, None)
        data.pop(MARKER_ASSET_CORRUPT_KEY, None)
        data.pop(MARKER_PROMPT_HINT_KEY, None)

    save_marker(marker, data)
    return {}


def handle_post_invocation(payload: dict[str, Any], *, repo_root: Path | None = None) -> dict[str, Any]:
    """Consume unified temp marker with zero git scans on normal turns."""
    marker = marker_path(payload)
    if not marker.exists():
        return {}
    data = load_marker(marker)
    clear_marker(marker)

    flat_code: list[dict[str, Any]] = []
    by_file = data.get(MARKER_CODE_VIOLATIONS_KEY)
    if isinstance(by_file, dict):
        for rel_path, items in by_file.items():
            if repo_root is not None and not (repo_root / rel_path).is_file():
                continue
            if isinstance(items, list):
                flat_code.extend(items)

    msg = _format_combined_message(
        code_violations=flat_code,
        asset_verify=data.get(MARKER_ASSET_VERIFY_KEY),
        asset_corrupt_error=data.get(MARKER_ASSET_CORRUPT_KEY),
        prompt_hint=data.get(MARKER_PROMPT_HINT_KEY),
    )
    if not msg:
        return {}
    return {HookResponseKey.INJECT_STEPS: [{HookResponseKey.SYSTEM_MESSAGE: {HookResponseKey.SYSTEM_MESSAGE: msg}}]}


def handle_stop(payload: dict[str, Any], repo_root: Path, *, harness: str) -> dict[str, Any]:
    """Run turn-end safety net respecting harness loop guards and output schemas."""
    marker = marker_path(payload)
    prior_hint = load_marker(marker).get(MARKER_PROMPT_HINT_KEY)
    clear_marker(marker)
    allow_resp: dict[str, Any] = {} if harness == Harness.CLAUDE else {HookResponseKey.DECISION: HookDecision.ALLOW}

    if payload.get(PayloadKey.CONTINUATION_ACTIVE) or payload.get(PayloadKey.STOP_HOOK_ACTIVE):
        return allow_resp
    reason = payload.get(PayloadKey.TERMINATION_REASON)
    if reason is not None and reason != STOP_REASON_NO_TOOL_CALL:
        return allow_resp

    code_violations = validate_dirty_worktree(repo_root)
    asset_verify: dict[str, Any] | None = None
    asset_corrupt_error: str | None = None
    try:
        if is_asset_provenance_enabled(repo_root):
            v = verify_ledger(repo_root)
            if not v[check_assets.VERIFY_OK_KEY]:
                asset_verify = v
    except LedgerCorruptError as exc:
        asset_corrupt_error = str(exc)

    msg = _format_combined_message(
        code_violations=code_violations,
        asset_verify=asset_verify,
        asset_corrupt_error=asset_corrupt_error,
        prompt_hint=prior_hint if asset_verify else None,
    )
    if not msg:
        return allow_resp

    if harness == Harness.ANTIGRAVITY:
        return {HookResponseKey.DECISION: HookDecision.CONTINUE, HookResponseKey.REASON: msg}
    if harness == Harness.CURSOR:
        return {
            HookResponseKey.DECISION: HookDecision.BLOCK,
            HookResponseKey.REASON: msg,
            HookResponseKey.FOLLOWUP_MESSAGE: msg,
        }
    return {HookResponseKey.DECISION: HookDecision.BLOCK, HookResponseKey.REASON: msg}


def dispatch(
    payload: dict[str, Any],
    *,
    repo_root: Path | None = None,
    harness: str | None = None,
    event: str | None = None,
    env: Mapping[str, str] | None = None,
) -> dict[str, Any]:
    """Dispatch a single hook payload for the detected harness and lifecycle event."""
    resolved_harness = Harness(harness) if harness is not None else detect_harness(payload, env=env)
    resolved_event = HookEvent(event) if event is not None else detect_event(payload)

    if resolved_event == HookEvent.POST_INVOCATION:
        return handle_post_invocation(payload, repo_root=repo_root)
    if resolved_event == HookEvent.POST_TOOL_USE:
        root = repo_root or resolve_workspace_root(payload, env=env)
        return handle_post_tool_use(payload, root, harness=resolved_harness)
    if resolved_event == HookEvent.STOP:
        root = repo_root or resolve_workspace_root(payload, env=env)
        return handle_stop(payload, root, harness=resolved_harness)
    return {} if resolved_harness == Harness.CLAUDE else {HookResponseKey.DECISION: HookDecision.ALLOW}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Unified Crenet Governance hook dispatcher.")
    parser.add_argument(
        "--harness",
        choices=[h.value for h in Harness],
        default=None,
        help="Optional override for harness auto-detection.",
    )
    parser.add_argument(
        "--event",
        choices=[e.value for e in CLI_HOOK_EVENTS],
        default=None,
        help="Optional override for lifecycle event auto-detection.",
    )
    args = parser.parse_args(argv)

    payload = read_stdin_payload()
    result = dispatch(payload, harness=args.harness, event=args.event)
    print(json.dumps(result))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
