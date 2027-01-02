#!/usr/bin/env python3
"""Deterministic commit-plan storage, drift detection, and `git next` runner.

Allows an AI agent to emit a commit chain plan once, then lets the developer step
through commits locally with zero AI tokens (`git next`). If the working tree,
staged index, or `HEAD` drifts mid-chain, `next` fails closed so the agent can fix
the current slice and replace only the remaining tail plan.
"""

from __future__ import annotations

from enum import StrEnum
import hashlib
import json
from pathlib import Path
from typing import Any, Iterable, Mapping

from verify_store import (
    UNBORN_HEAD,
    atomic_write_json,
    compute_staged_verify_key,
    resolve_git_dir,
)

PLAN_FILENAME = "crenet-commit-plan.json"
PLAN_VERSION = 1
MISSING_FILE_SENTINEL = "MISSING"


class PlanKey(StrEnum):
    """JSON field names used in commit-plan manifests and steps."""

    COMMITTED = "committed"
    COMPLETED = "completed"
    CURSOR = "cursor"
    DIFF_STAT = "diff_stat"
    ERRORS = "errors"
    EXPECTED_HEAD = "expected_head"
    EXPECTED_STAGED_KEY = "expected_staged_key"
    FILES = "files"
    FUTURE_FILE_HASHES = "future_file_hashes"
    HUNKS = "hunks"
    INDEX = "index"
    LINES = "lines"
    MESSAGE = "message"
    NEXT_STEP = "next_step"
    PASSED = "passed"
    SHA = "sha"
    STAGED_CURRENT = "staged_current"
    STEPS = "steps"
    TOTAL = "total"
    VERIFY = "verify"
    VERIFY_COMMANDS = "verify_commands"
    VERSION = "version"
    WARNINGS = "warnings"


class PlanAction(StrEnum):
    """Supported actions for the `atomic_commit.py plan` subcommand."""

    SHOW = "show"
    CLEAR = "clear"


def plan_file_path(repo: Path, override: Path | None = None) -> Path:
    """Return the path to the active commit-plan manifest for `repo`."""
    if override is not None:
        return override.resolve()
    return resolve_git_dir(repo) / PLAN_FILENAME


def current_head_or_unborn(repo: Path) -> str:
    """Return `HEAD` commit SHA, or `UNBORN` for an unborn branch."""
    import atomic_commit

    res = atomic_commit.run_git(["rev-parse", "--verify", "HEAD"], repo, check=False)
    sha = res.stdout.strip()
    return sha if res.returncode == 0 and sha else UNBORN_HEAD


def extract_step_paths(step: Mapping[str, Any]) -> set[str]:
    """Collect all repository-relative file paths referenced by a plan step."""
    paths: set[str] = set()
    for rel in step.get(PlanKey.FILES) or []:
        if isinstance(rel, str) and rel.strip():
            paths.add(rel.strip())
    for key in (PlanKey.HUNKS, PlanKey.LINES):
        for spec in step.get(key) or []:
            if isinstance(spec, str) and ":" in spec:
                file_part = spec.rsplit(":", 1)[0].strip()
                if file_part:
                    paths.add(file_part)
    return paths


def hash_worktree_files(repo: Path, paths: Iterable[str]) -> dict[str, str]:
    """Compute SHA-256 digests (or `MISSING`) for each repo-relative working-tree file."""
    digests: dict[str, str] = {}
    for rel_path in sorted(set(paths)):
        full = repo / rel_path
        if full.is_file() or full.is_symlink():
            try:
                digests[rel_path] = hashlib.sha256(full.read_bytes()).hexdigest()
            except OSError:
                digests[rel_path] = MISSING_FILE_SENTINEL
        else:
            digests[rel_path] = MISSING_FILE_SENTINEL
    return digests


def _normalize_step(raw_step: Any, index: int) -> dict[str, Any]:
    if not isinstance(raw_step, dict):
        raise ValueError(f"Plan step {index} must be a JSON object.")
    message = str(raw_step.get(PlanKey.MESSAGE) or "").strip()
    if not message:
        raise ValueError(f"Plan step {index} is missing a non-empty 'message'.")
    files = [str(x).strip() for x in (raw_step.get(PlanKey.FILES) or []) if str(x).strip()]
    hunks = [str(x).strip() for x in (raw_step.get(PlanKey.HUNKS) or []) if str(x).strip()]
    lines = [str(x).strip() for x in (raw_step.get(PlanKey.LINES) or []) if str(x).strip()]
    verify_raw = raw_step.get(PlanKey.VERIFY_COMMANDS) or raw_step.get(PlanKey.VERIFY) or []
    verify_commands = [str(x).strip() for x in verify_raw if str(x).strip()]
    if not (files or hunks or lines):
        raise ValueError(f"Plan step {index} must specify at least one of 'files', 'hunks', or 'lines'.")
    return {
        PlanKey.MESSAGE: message,
        PlanKey.FILES: files,
        PlanKey.HUNKS: hunks,
        PlanKey.LINES: lines,
        PlanKey.VERIFY_COMMANDS: verify_commands,
    }


def _stage_step(repo: Path, step: Mapping[str, Any]) -> None:
    import atomic_commit

    if atomic_commit.has_head_commit(repo):
        atomic_commit.run_git(["reset"], repo)
    else:
        atomic_commit.run_git(["rm", "--cached", "-r", "--quiet", "."], repo, check=False)

    files = step.get(PlanKey.FILES) or []
    if files:
        atomic_commit.run_git(["add", "--", *files], repo)
    for spec in step.get(PlanKey.HUNKS) or []:
        file_path, indices = atomic_commit._parse_hunk_spec(spec)
        atomic_commit.stage_file_hunks(repo, file_path, indices)
    for lspec in step.get(PlanKey.LINES) or []:
        file_path, ranges = atomic_commit.parse_line_spec(lspec)
        atomic_commit.stage_file_lines(repo, file_path, ranges)


def load_commit_plan(repo: Path, *, plan_path_override: Path | None = None) -> dict[str, Any] | None:
    """Load the active commit plan dict, or return None when absent."""
    p = plan_file_path(repo, plan_path_override)
    if not p.is_file():
        return None
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise ValueError(f"Failed to read commit plan '{p}': {exc}") from exc
    return data if isinstance(data, dict) else None


def clear_commit_plan(repo: Path, *, plan_path_override: Path | None = None) -> bool:
    """Delete the active commit plan file if present, returning True if it existed."""
    p = plan_file_path(repo, plan_path_override)
    existed = p.exists()
    p.unlink(missing_ok=True)
    return existed


def save_commit_plan(
    repo: Path,
    steps: list[dict[str, Any]],
    *,
    stage_first: bool = False,
    skip_worktree: bool = False,
    plan_path_override: Path | None = None,
) -> dict[str, Any]:
    """Validate, persist, and optionally stage+verify step 1 of a commit plan."""
    import atomic_commit

    if not isinstance(steps, list) or not steps:
        raise ValueError("Commit plan must be a non-empty list of step objects.")
    normalized = [_normalize_step(s, idx + 1) for idx, s in enumerate(steps)]

    if stage_first:
        _stage_step(repo, normalized[0])
        verify = atomic_commit.verify_staged_slice(
            repo,
            commands=normalized[0][PlanKey.VERIFY_COMMANDS],
            skip_worktree=skip_worktree,
        )
        if not verify[PlanKey.PASSED]:
            err_lines = "\n".join(f"  - {e}" for e in verify[PlanKey.ERRORS])
            raise ValueError(f"Step 1 verification failed:\n{err_lines}")
        staged_current = True
    else:
        staged_current = bool(atomic_commit.get_staged_files(repo))

    future_steps = normalized[1:] if staged_current else normalized
    future_paths: set[str] = set()
    for st in future_steps:
        future_paths.update(extract_step_paths(st))

    plan: dict[str, Any] = {
        PlanKey.VERSION: PLAN_VERSION,
        PlanKey.CURSOR: 0,
        PlanKey.STAGED_CURRENT: staged_current,
        PlanKey.EXPECTED_HEAD: current_head_or_unborn(repo),
        PlanKey.EXPECTED_STAGED_KEY: compute_staged_verify_key(repo) if staged_current else None,
        PlanKey.FUTURE_FILE_HASHES: hash_worktree_files(repo, future_paths),
        PlanKey.STEPS: normalized,
    }
    atomic_write_json(plan_file_path(repo, plan_path_override), plan)
    return plan


def _head_parent_or_unborn(repo: Path) -> str | None:
    """Return `HEAD^` SHA, `UNBORN` for a root commit, or `None` if unborn."""
    import atomic_commit

    res = atomic_commit.run_git(["rev-parse", "--verify", "HEAD^"], repo, check=False)
    sha = res.stdout.strip()
    if res.returncode == 0 and sha:
        return sha
    if atomic_commit.has_head_commit(repo):
        return UNBORN_HEAD
    return None


def _is_manual_commit_of_current_step(
    repo: Path,
    plan: Mapping[str, Any],
) -> tuple[bool, bool]:
    """Detect whether the user manually ran `git commit` on the staged slice.

    Returns `(was_manually_committed, matches_expected_verify_key)`.
    """
    import atomic_commit

    if not plan.get(PlanKey.STAGED_CURRENT):
        return (False, False)
    cur_head = current_head_or_unborn(repo)
    expected_head = str(plan.get(PlanKey.EXPECTED_HEAD) or UNBORN_HEAD)
    if cur_head == expected_head:
        return (False, False)
    if _head_parent_or_unborn(repo) != expected_head:
        return (False, False)
    if atomic_commit.get_staged_files(repo):
        return (False, False)
    reconstructed_key = compute_staged_verify_key(repo, head_override=expected_head)
    return (True, reconstructed_key == plan.get(PlanKey.EXPECTED_STAGED_KEY))


def detect_plan_drift(
    repo: Path,
    plan: Mapping[str, Any],
    *,
    allow_staged_edits: bool = False,
) -> tuple[list[str], list[str]]:
    """Detect drift in `HEAD`, staged index, and future step files.

    Returns `(blocking_drifts, drift_warnings)`:
      - `HEAD`, staged index, and files belonging to the *upcoming* step fail closed.
      - Files belonging only to *later* steps fail open with a warning until that step
        becomes the upcoming phase.
    """
    blocking_drifts: list[str] = []
    drift_warnings: list[str] = []

    cur_head = current_head_or_unborn(repo)
    expected_head = str(plan.get(PlanKey.EXPECTED_HEAD) or UNBORN_HEAD)
    manual_committed, manual_key_ok = _is_manual_commit_of_current_step(repo, plan)
    if cur_head != expected_head:
        if manual_committed:
            if not manual_key_ok and not allow_staged_edits:
                reconstructed_key = compute_staged_verify_key(repo, head_override=expected_head)
                blocking_drifts.append(
                    f"Current step was committed manually at {cur_head[:12]} with modified staged content "
                    f"(expected verify key {plan.get(PlanKey.EXPECTED_STAGED_KEY)}, got {reconstructed_key}). "
                    "Re-run with --allow-staged-edits if intentional."
                )
        else:
            blocking_drifts.append(f"HEAD moved from {expected_head[:12]} to {cur_head[:12]}.")
    elif plan.get(PlanKey.STAGED_CURRENT) and not allow_staged_edits:
        cur_stage = compute_staged_verify_key(repo)
        expected_stage = plan.get(PlanKey.EXPECTED_STAGED_KEY)
        if cur_stage != expected_stage:
            blocking_drifts.append(
                f"Staged index changed (expected verify key {expected_stage}, got {cur_stage}). "
                "Re-run with --allow-staged-edits if you intentionally tweaked the staged slice."
            )

    cursor = int(plan.get(PlanKey.CURSOR, 0))
    steps = list(plan.get(PlanKey.STEPS) or [])
    upcoming_idx = (cursor + 1) if plan.get(PlanKey.STAGED_CURRENT) else cursor
    upcoming_paths = extract_step_paths(steps[upcoming_idx]) if 0 <= upcoming_idx < len(steps) else set()

    future_hashes = plan.get(PlanKey.FUTURE_FILE_HASHES) or {}
    if isinstance(future_hashes, dict) and future_hashes:
        actual_hashes = hash_worktree_files(repo, future_hashes.keys())
        for rel_path, expected_hash in sorted(future_hashes.items()):
            actual_hash = actual_hashes.get(rel_path, MISSING_FILE_SENTINEL)
            if actual_hash != expected_hash:
                if rel_path in upcoming_paths:
                    blocking_drifts.append(
                        f"Upcoming step {upcoming_idx + 1}/{len(steps)} file changed in working tree: {rel_path}"
                    )
                else:
                    later_nums = [
                        str(idx + 1)
                        for idx in range(upcoming_idx + 1, len(steps))
                        if rel_path in extract_step_paths(steps[idx])
                    ]
                    step_note = f" (step {', '.join(later_nums)})" if later_nums else ""
                    drift_warnings.append(
                        f"Later step file changed in working tree: {rel_path}{step_note}; "
                        "unaffected for upcoming step."
                    )

    return blocking_drifts, drift_warnings


def advance_commit_plan(
    repo: Path,
    *,
    no_verify: bool = False,
    skip_worktree: bool = False,
    allow_staged_edits: bool = False,
    plan_path_override: Path | None = None,
) -> dict[str, Any]:
    """Commit the currently staged slice, then stage and verify the next step in the plan."""
    import atomic_commit

    plan = load_commit_plan(repo, plan_path_override=plan_path_override)
    if plan is None:
        raise ValueError(
            "No active commit plan found. Emit one with `atomic_commit.py plan --set <file>` first."
        )

    blocking_drifts, drift_warnings = detect_plan_drift(
        repo, plan, allow_staged_edits=allow_staged_edits
    )
    if blocking_drifts:
        details = "\n".join(f"  - {d}" for d in blocking_drifts)
        raise ValueError(
            f"Commit plan drift detected; refusing to advance:\n{details}\n"
            "Fix the current slice and refresh the remaining tail plan with `atomic_commit.py plan --set <file>`."
        )

    cursor = int(plan.get(PlanKey.CURSOR, 0))
    steps = list(plan.get(PlanKey.STEPS) or [])
    p_path = plan_file_path(repo, plan_path_override)
    committed_step: dict[str, Any] | None = None
    manual_committed, _manual_key_ok = _is_manual_commit_of_current_step(repo, plan)

    if plan.get(PlanKey.STAGED_CURRENT):
        if manual_committed:
            committed_sha = current_head_or_unborn(repo)
            subject = (
                atomic_commit.run_git(["log", "-1", "--pretty=%s"], repo, check=False).stdout.strip()
                or steps[cursor][PlanKey.MESSAGE]
            )
            committed_step = {
                PlanKey.INDEX: cursor + 1,
                PlanKey.TOTAL: len(steps),
                PlanKey.SHA: committed_sha,
                PlanKey.MESSAGE: subject,
            }
        else:
            atomic_commit.run_git(["commit", "-m", steps[cursor][PlanKey.MESSAGE]], repo)
            committed_sha = current_head_or_unborn(repo)
            committed_step = {
                PlanKey.INDEX: cursor + 1,
                PlanKey.TOTAL: len(steps),
                PlanKey.SHA: committed_sha,
                PlanKey.MESSAGE: steps[cursor][PlanKey.MESSAGE],
            }
        cursor += 1

    if cursor >= len(steps):
        p_path.unlink(missing_ok=True)
        return {
            PlanKey.COMPLETED: True,
            PlanKey.COMMITTED: committed_step,
            PlanKey.NEXT_STEP: None,
            PlanKey.DIFF_STAT: "",
            PlanKey.WARNINGS: drift_warnings,
        }

    next_step = steps[cursor]
    _stage_step(repo, next_step)

    # Persist cursor advancement BEFORE verify so a verify failure never double-commits.
    plan[PlanKey.CURSOR] = cursor
    plan[PlanKey.STAGED_CURRENT] = False
    plan[PlanKey.EXPECTED_HEAD] = current_head_or_unborn(repo)
    plan[PlanKey.EXPECTED_STAGED_KEY] = None
    atomic_write_json(p_path, plan)

    if not no_verify:
        verify = atomic_commit.verify_staged_slice(
            repo,
            commands=next_step.get(PlanKey.VERIFY_COMMANDS) or [],
            skip_worktree=skip_worktree,
        )
        if not verify[PlanKey.PASSED]:
            err_lines = "\n".join(f"  - {e}" for e in verify[PlanKey.ERRORS])
            raise ValueError(f"Next slice verification failed:\n{err_lines}")

    future_paths: set[str] = set()
    for st in steps[cursor + 1 :]:
        future_paths.update(extract_step_paths(st))

    prior_hashes = plan.get(PlanKey.FUTURE_FILE_HASHES)
    prior_map = prior_hashes if isinstance(prior_hashes, dict) else {}
    fresh_hashes = hash_worktree_files(repo, future_paths)
    plan[PlanKey.STAGED_CURRENT] = True
    plan[PlanKey.EXPECTED_STAGED_KEY] = compute_staged_verify_key(repo)
    plan[PlanKey.FUTURE_FILE_HASHES] = {
        p: str(prior_map[p]) if p in prior_map else fresh_hashes[p]
        for p in sorted(future_paths)
    }
    atomic_write_json(p_path, plan)

    diff_stat = atomic_commit.run_git(["diff", "--cached", "--stat"], repo).stdout
    return {
        PlanKey.COMPLETED: False,
        PlanKey.COMMITTED: committed_step,
        PlanKey.NEXT_STEP: {
            PlanKey.INDEX: cursor + 1,
            PlanKey.TOTAL: len(steps),
            PlanKey.MESSAGE: next_step[PlanKey.MESSAGE],
        },
        PlanKey.DIFF_STAT: diff_stat,
        PlanKey.WARNINGS: drift_warnings,
    }
