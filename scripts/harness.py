"""Centralized harness detection, payload parsing, workspace discovery, and git/diff helpers.

Imported by `hook.py`, `code_validations.py`, `check_assets.py`, `atomic_commit.py`,
and `ledger.py` so every governance entrypoint shares a single source of truth.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
from typing import Any, Mapping

GOVERNANCE_CONFIG_REL_PATH = ".crenet-governance.json"
DEFAULT_MARKER_PREFIX = "crenet-governance-hook"

CODE_EDIT_TOOLS = frozenset(
    {
        "write_file",
        "create_file",
        "edit_file",
        "update_file",
        "apply_patch",
        "replace_file_content",
        "multi_replace_file_content",
        "write_to_file",
        "Write",
        "Edit",
        "MultiEdit",
    }
)

FILE_ARG_KEYS = (
    "Path",
    "AbsolutePath",
    "TargetFile",
    "file_path",
    "filePath",
    "path",
    "target_file",
)

DIFF_FILE_HEADER_RE = re.compile(r"^\+\+\+ b/(.+)$")
DIFF_HUNK_HEADER_RE = re.compile(r"^@@ -\d+(?:,\d+)? \+(\d+)(?:,(\d+))? @@")


def find_repo_root(start_dir: Path | None = None) -> Path:
    """Resolve the repository root (containing `.git` or `docs/assets_ledger.json`)."""
    cur = (start_dir or Path.cwd()).resolve()
    for candidate in (cur, *cur.parents):
        if (candidate / ".git").exists() or (candidate / "docs" / "assets_ledger.json").exists():
            return candidate
    return cur


def run_git_cmd(args: list[str], repo_root: Path) -> subprocess.CompletedProcess[str]:
    """Run a git command returning UTF-8 stdout/stderr (with replacement for binary diffs)."""
    return subprocess.run(
        ["git", *args],
        cwd=str(repo_root),
        text=True,
        encoding="utf-8",
        errors="replace",
        capture_output=True,
        check=False,
    )


def warn_stderr(context: str, message: str) -> None:
    """Emit a single-line governance warning to stderr (never corrupting stdout JSON)."""
    print(f"[crenet-governance] {context}: {message}", file=sys.stderr)


def load_governance_config(
    repo_root: Path | None,
    *,
    staged: Mapping[str, str] | None = None,
    strict: bool = True,
) -> dict[str, Any]:
    """Load `.crenet-governance.json` (from index/`HEAD` when `staged` is supplied).

    When `strict=True` (default), unreadable, malformed, or non-object configs raise `ValueError`.
    When `strict=False` (for non-blocking hooks), a warning is logged to stderr and `{}` is returned.
    """
    if repo_root is None:
        return {}

    raw_text: str | None = None
    source_label = GOVERNANCE_CONFIG_REL_PATH
    if staged is not None:
        if GOVERNANCE_CONFIG_REL_PATH in staged:
            if staged[GOVERNANCE_CONFIG_REL_PATH] == "D":
                return {}
            source_label = f":{GOVERNANCE_CONFIG_REL_PATH}"
            res = run_git_cmd(["show", source_label], repo_root)
            if res.returncode == 0:
                raw_text = res.stdout
        elif run_git_cmd(["cat-file", "-e", f"HEAD:{GOVERNANCE_CONFIG_REL_PATH}"], repo_root).returncode == 0:
            source_label = f"HEAD:{GOVERNANCE_CONFIG_REL_PATH}"
            res = run_git_cmd(["show", source_label], repo_root)
            if res.returncode == 0:
                raw_text = res.stdout
    else:
        cfg_path = repo_root / GOVERNANCE_CONFIG_REL_PATH
        if cfg_path.is_file():
            try:
                raw_text = cfg_path.read_text(encoding="utf-8")
            except OSError as exc:
                msg = f"Failed to read {source_label}: {exc}"
                if strict:
                    raise ValueError(msg) from exc
                warn_stderr("config", msg)
                return {}

    if not raw_text:
        return {}
    try:
        data = json.loads(raw_text)
    except json.JSONDecodeError as exc:
        msg = f"Invalid JSON in {source_label}: {exc}"
        if strict:
            raise ValueError(msg) from exc
        warn_stderr("config", msg)
        return {}
    if not isinstance(data, dict):
        msg = f"Expected JSON object in {source_label}, got {type(data).__name__}"
        if strict:
            raise ValueError(msg)
        warn_stderr("config", msg)
        return {}
    return data


def compute_changed_new_lines_from_diff(diff_text: str) -> set[int]:
    """Return 1-based added/modified line numbers from unified diff body (`-U0` or `-U<k>`)."""
    changed: set[int] = set()
    cur_new: int | None = None
    for line in diff_text.splitlines():
        m = DIFF_HUNK_HEADER_RE.match(line)
        if m:
            cur_new = int(m.group(1))
            continue
        if line.startswith(("diff --git ", "--- ", "+++ ")):
            cur_new = None
            continue
        if cur_new is None:
            continue
        if line.startswith("+"):
            changed.add(cur_new)
            cur_new += 1
        elif line.startswith(" "):
            cur_new += 1
    return changed


def compute_changed_lines_map(
    repo_root: Path,
    *,
    cached: bool = False,
    paths: list[str] | None = None,
) -> dict[str, set[int]]:
    """Run a single rename-aware `git diff -M -U0` mapping `rel_path -> changed_new_lines`."""
    args = ["diff", "--no-color", "-M", "-U0", "--cached" if cached else "HEAD"]
    if paths:
        args.extend(["--", *paths])
    res = run_git_cmd(args, repo_root)
    if res.returncode != 0 or not res.stdout:
        return {}

    changed_map: dict[str, set[int]] = {}
    current_path: str | None = None
    section_lines: list[str] = []

    def _flush() -> None:
        if current_path is not None:
            changed_map[current_path] = compute_changed_new_lines_from_diff("\n".join(section_lines))

    for line in res.stdout.splitlines():
        if line.startswith("diff --git "):
            _flush()
            current_path = None
            section_lines = [line]
            continue
        if line.startswith("+++ "):
            m = DIFF_FILE_HEADER_RE.match(line)
            if m:
                current_path = m.group(1).strip()
            else:
                current_path = None
            section_lines.append(line)
            continue
        section_lines.append(line)
    _flush()
    return changed_map
