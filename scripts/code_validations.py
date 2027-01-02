#!/usr/bin/env python3
"""Static code-validation runner, commit-gate helper, and standalone CLI linter.

Validation rules live in `scripts/validators/` and auto-register via
`validators.register_validator(...)`. Lifecycle hooks are routed by `scripts/hook.py`.
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys
from typing import Any, Mapping

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

from commit_sizing import _matches_repo_glob, classify_file_role  # noqa: E402
from harness import (  # noqa: E402, F401
    GitStatus,
    PayloadKey,
    WarnContext,
    compute_changed_lines_map,
    compute_changed_new_lines_from_diff,
    extract_candidate_file,
    find_repo_root,
    load_governance_config,
    run_git_cmd,
    warn_stderr,
)
from validators import (  # noqa: E402, F401
    VALIDATORS,
    CodeValidator,
    CodeViolation,
    is_declaration_file,
    register_validator,
    supported_extensions,
)

CODE_VALIDATIONS_CONFIG_KEY = "code_validations"
FILE_ROLE_GENERATED = "generated"
FILE_ROLE_TEST = "test"
CONFIG_ENABLED_KEY = "enabled"
CONFIG_DISABLED_RULES_KEY = "disabled_rules"
CONFIG_UNSCOPED_EXCLUDE_KEY = "unscoped_exclude"
VIOLATION_PATH_KEY = "path"
VIOLATION_LINE_KEY = "line"
VIOLATION_RULE_ID_KEY = "rule_id"
VIOLATION_MESSAGE_KEY = "message"
RESULT_PASSED_KEY = "passed"
RESULT_VIOLATIONS_KEY = "violations"
RESULT_ERROR_KEY = "error"


def read_source_for_validation(path: Path, rel_path: str, *, strict: bool = False) -> str | None:
    """Read a UTF-8 source file for validation, warning on decode/I/O errors (or raising when `strict=True`)."""
    try:
        return path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        msg = f"Failed to read '{rel_path}': {exc}"
        if strict:
            raise ValueError(msg) from exc
        warn_stderr(WarnContext.CODE_VALIDATIONS, msg)
        return None


def _load_full_validation_config(
    repo_root: Path | None,
    *,
    staged: Mapping[str, str] | None = None,
    strict: bool = True,
) -> tuple[bool, set[str], dict[str, tuple[str, ...]]]:
    """Load `(enabled, disabled_rules, unscoped_exclude)` from `.crenet-governance.json`."""
    data = load_governance_config(repo_root, staged=staged, strict=strict)
    if CODE_VALIDATIONS_CONFIG_KEY not in data:
        return (True, set(), {})
    val = data[CODE_VALIDATIONS_CONFIG_KEY]
    if val is False:
        return (False, set(), {})
    if isinstance(val, dict):
        enabled = bool(val.get(CONFIG_ENABLED_KEY, True))
        raw_disabled = val.get(CONFIG_DISABLED_RULES_KEY, [])
        disabled = (
            {str(r).strip() for r in raw_disabled if str(r).strip()}
            if isinstance(raw_disabled, list)
            else set()
        )
        raw_unscoped = val.get(CONFIG_UNSCOPED_EXCLUDE_KEY, {})
        unscoped_exclude: dict[str, tuple[str, ...]] = {}
        if isinstance(raw_unscoped, dict):
            for rule_id, patterns in raw_unscoped.items():
                if isinstance(patterns, list):
                    cleaned = tuple(str(p).strip() for p in patterns if str(p).strip())
                    if cleaned:
                        unscoped_exclude[str(rule_id).strip()] = cleaned
        return (enabled, disabled, unscoped_exclude)
    return (True, set(), {})


def load_validation_config(
    repo_root: Path | None,
    *,
    staged: Mapping[str, str] | None = None,
    strict: bool = True,
) -> tuple[bool, set[str]]:
    """Load `(enabled, disabled_rules)` from `.crenet-governance.json` key `code_validations`."""
    enabled, disabled, _unscoped = _load_full_validation_config(repo_root, staged=staged, strict=strict)
    return (enabled, disabled)


def validate_file_content(
    rel_path: str,
    content: str,
    *,
    repo_root: Path | None = None,
    changed_lines: set[int] | None = None,
    staged: Mapping[str, str] | None = None,
    strict: bool = True,
) -> list[CodeViolation]:
    """Run all enabled validators applicable to `rel_path` against `content`."""
    enabled, disabled_rules, unscoped_exclude = _load_full_validation_config(
        repo_root, staged=staged, strict=strict
    )
    role = classify_file_role(rel_path)
    if not enabled or role == FILE_ROLE_GENERATED:
        return []

    ext = Path(rel_path).suffix.lower()
    is_decl = is_declaration_file(rel_path)
    violations: list[CodeViolation] = []

    for validator in VALIDATORS:
        if validator.rule_id in disabled_rules:
            continue
        if ext not in validator.extensions:
            continue
        if validator.skip_declarations and is_decl:
            continue
        if validator.skip_tests and role == FILE_ROLE_TEST:
            continue
        if changed_lines is None:
            patterns = unscoped_exclude.get(validator.rule_id, ())
            if any(_matches_repo_glob(rel_path, pat) for pat in patterns):
                continue
        for v in validator.check_fn(rel_path, content):
            if changed_lines is None or any(ln in changed_lines for ln in range(v.line, v.end_line + 1)):
                violations.append(v)

    return violations


def validate_staged_file(
    repo_root: Path,
    rel_path: str,
    staged_content: str,
    *,
    exists_in_head: bool,
    staged: Mapping[str, str] | None = None,
    changed_lines_override: set[int] | None = None,
) -> list[CodeViolation]:
    """Validate a staged file, diff-scoped to changed lines when it already exists in `HEAD`."""
    changed_lines: set[int] | None = changed_lines_override
    if changed_lines is None and exists_in_head:
        diff_map = compute_changed_lines_map(repo_root, cached=True, paths=[rel_path])
        changed_lines = diff_map.get(rel_path, set())
        if not changed_lines:
            return []
    elif changed_lines is not None and exists_in_head and not changed_lines:
        return []
    return validate_file_content(
        rel_path,
        staged_content,
        repo_root=repo_root,
        changed_lines=changed_lines,
        staged=staged,
    )


def validate_staged_index(repo_root: Path) -> list[CodeViolation]:
    """Validate all staged non-deleted files in `repo_root`."""
    head_ok = run_git_cmd(["rev-parse", "--verify", "HEAD"], repo_root).returncode == 0
    if head_ok:
        ns_res = run_git_cmd(["diff", "--cached", "--name-status", "-M", "--diff-filter=ACMR"], repo_root)
        staged_map: dict[str, str] = {}
        files: list[str] = []
        for line in ns_res.stdout.splitlines():
            parts = line.split("\t")
            if not parts or not parts[0]:
                continue
            code = parts[0][0]
            rel_path = parts[-1].strip()
            if rel_path:
                staged_map[rel_path] = code
                files.append(rel_path)
    else:
        ns_res = run_git_cmd(["ls-files", "--cached"], repo_root)
        files = [ln.strip() for ln in ns_res.stdout.splitlines() if ln.strip()]
        staged_map = {f: GitStatus.ADDED for f in files}

    changed_map = compute_changed_lines_map(repo_root, cached=True) if head_ok else {}
    exts = supported_extensions()
    violations: list[CodeViolation] = []
    for rel_path in files:
        if Path(rel_path).suffix.lower() not in exts:
            continue
        blob_res = run_git_cmd(["show", f":{rel_path}"], repo_root)
        if blob_res.returncode != 0:
            continue
        status_code = staged_map.get(rel_path, GitStatus.MODIFIED)
        in_head = head_ok and (
            status_code == GitStatus.RENAMED
            or run_git_cmd(["cat-file", "-e", f"HEAD:{rel_path}"], repo_root).returncode == 0
        )
        override = changed_map.get(rel_path, set()) if in_head else None
        violations.extend(
            validate_staged_file(
                repo_root,
                rel_path,
                blob_res.stdout,
                exists_in_head=in_head,
                staged=staged_map,
                changed_lines_override=override,
            )
        )
    return violations


def validate_repo(repo_root: Path, files: list[str] | None = None) -> list[CodeViolation]:
    """Validate specified files or all tracked/untracked non-ignored files in `repo_root`."""
    exts = supported_extensions()
    repo_resolved = repo_root.resolve()
    candidates: list[str] = []
    if files:
        for f in files:
            p = Path(f)
            full = p.resolve() if p.is_absolute() else (repo_resolved / p).resolve()
            if not full.is_relative_to(repo_resolved):
                raise ValueError(f"Path '{f}' is outside repository root '{repo_resolved}'.")
            if not full.is_file() or full.is_symlink():
                raise ValueError(f"Explicit file '{f}' does not exist or is not a regular file.")
            candidates.append(full.relative_to(repo_resolved).as_posix())
    else:
        ls_res = run_git_cmd(["ls-files", "--cached", "--others", "--exclude-standard"], repo_root)
        candidates = [ln.strip() for ln in ls_res.stdout.splitlines() if ln.strip()]

    violations: list[CodeViolation] = []
    for rel_path in candidates:
        if Path(rel_path).suffix.lower() not in exts:
            continue
        full_path = repo_root / rel_path
        if not full_path.is_file() or full_path.is_symlink():
            continue
        content = read_source_for_validation(full_path, rel_path, strict=bool(files))
        if content is None:
            continue
        violations.extend(validate_file_content(rel_path, content, repo_root=repo_root, strict=True))
    return violations


def validate_hook_target(payload: dict[str, Any], repo_root: Path) -> tuple[str | None, list[CodeViolation]]:
    """Validate the target file of a write/edit hook payload (diff-scoped against `HEAD`)."""
    if payload.get(PayloadKey.ERROR):
        return (None, [])
    raw_path = extract_candidate_file(payload)
    if not raw_path or Path(raw_path).suffix.lower() not in supported_extensions():
        return (None, [])

    candidate = Path(raw_path)
    repo_resolved = repo_root.resolve()
    full_path = candidate.resolve() if candidate.is_absolute() else (repo_resolved / candidate).resolve()
    if not full_path.is_relative_to(repo_resolved):
        return (None, [])
    rel_path = full_path.relative_to(repo_resolved).as_posix()
    if not full_path.is_file() or full_path.is_symlink():
        # Return rel_path so callers clear any stale marker entry for a deleted file.
        return (rel_path, [])

    content = read_source_for_validation(full_path, rel_path, strict=False)
    if content is None:
        return (rel_path, [])

    changed_lines: set[int] | None = None
    is_tracked = run_git_cmd(["ls-files", "--error-unmatch", "--", rel_path], repo_root).returncode == 0
    if is_tracked and run_git_cmd(["rev-parse", "--verify", "HEAD"], repo_root).returncode == 0:
        diff_map = compute_changed_lines_map(repo_root, cached=False, paths=[rel_path])
        if rel_path in diff_map:
            changed_lines = diff_map[rel_path]
            if not changed_lines:
                return (rel_path, [])
        elif run_git_cmd(["cat-file", "-e", f"HEAD:{rel_path}"], repo_root).returncode == 0:
            return (rel_path, [])

    return (
        rel_path,
        validate_file_content(
            rel_path, content, repo_root=repo_root, changed_lines=changed_lines, strict=False
        ),
    )


def format_hook_violation_message(violations: list[CodeViolation | dict[str, Any]]) -> str:
    """Format concise, actionable guidance for agent hooks."""
    items = [
        v.format_diagnostic()
        if isinstance(v, CodeViolation)
        else f"{v.get(VIOLATION_PATH_KEY)}:{v.get(VIOLATION_LINE_KEY)}: [{v.get(VIOLATION_RULE_ID_KEY)}] {v.get(VIOLATION_MESSAGE_KEY)}"
        for v in violations[:8]
    ]
    extra = f" (+{len(violations) - 8} more)" if len(violations) > 8 else ""
    return "[CODE STANDARDS VALIDATION FAILED] " + " | ".join(items) + extra


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Crenet Governance code validation linter CLI.")
    parser.add_argument("--repo", default=".", help="Target repository root (default: current directory).")
    parser.add_argument("--staged", action="store_true", help="Validate staged files in the Git index.")
    parser.add_argument("--files", nargs="+", default=None, help="Specific files to validate.")
    parser.add_argument("--json", action="store_true", help="Emit JSON output.")
    args = parser.parse_args(argv)

    repo_root = find_repo_root(Path(args.repo))
    try:
        violations = (
            validate_staged_index(repo_root) if args.staged else validate_repo(repo_root, files=args.files)
        )
    except ValueError as exc:
        if args.json:
            print(json.dumps({RESULT_PASSED_KEY: False, RESULT_ERROR_KEY: str(exc), RESULT_VIOLATIONS_KEY: []}))
        else:
            print(f"ERROR: {exc}", file=sys.stderr)
        return 2

    if args.json:
        print(
            json.dumps(
                {
                    RESULT_PASSED_KEY: not violations,
                    RESULT_VIOLATIONS_KEY: [v.to_dict() for v in violations],
                }
            )
        )
    elif violations:
        for v in violations:
            print(v.format_diagnostic())
    else:
        print("OK: 0 code-validation violations.")
    return 1 if violations else 0


if __name__ == "__main__":
    raise SystemExit(main())
