"""Centralized harness detection, payload parsing, workspace discovery, and git/diff helpers.

Imported by `hook.py`, `code_validations.py`, `check_assets.py`, `atomic_commit.py`,
and `ledger.py` so every governance entrypoint shares a single source of truth.
"""

from __future__ import annotations

from enum import StrEnum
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
CLAUDE_PROJECT_DIR_ENV = "CLAUDE_PROJECT_DIR"
STOP_REASON_NO_TOOL_CALL = "NO_TOOL_CALL"

MARKER_CODE_VIOLATIONS_KEY = "code_violations_by_file"
MARKER_ASSET_VERIFY_KEY = "asset_verify"
MARKER_ASSET_CORRUPT_KEY = "asset_corrupt_error"
MARKER_PROMPT_HINT_KEY = "prompt_hint"


class Harness(StrEnum):
    """Supported agent harnesses invoking governance hooks."""

    ANTIGRAVITY = "antigravity"
    CLAUDE = "claude"
    CURSOR = "cursor"


class HookEvent(StrEnum):
    """Normalized lifecycle events across supported harnesses."""

    POST_TOOL_USE = "post_tool_use"
    POST_INVOCATION = "post_invocation"
    STOP = "stop"
    UNKNOWN = "unknown"


CLI_HOOK_EVENTS: tuple[HookEvent, ...] = (
    HookEvent.POST_TOOL_USE,
    HookEvent.POST_INVOCATION,
    HookEvent.STOP,
)


class HookDecision(StrEnum):
    """Normalized decision values emitted by governance hooks."""

    ALLOW = "allow"
    BLOCK = "block"
    CONTINUE = "continue"


class GitStatus(StrEnum):
    """Single/double-character git status codes used by governance checks."""

    ADDED = "A"
    COPIED = "C"
    DELETED = "D"
    MODIFIED = "M"
    RENAMED = "R"
    UNTRACKED = "??"


SHELL_EXEC_TOOLS = frozenset({"run_command", "Bash"})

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
            if staged[GOVERNANCE_CONFIG_REL_PATH] == GitStatus.DELETED:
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


def read_stdin_payload() -> dict[str, Any]:
    """Read a JSON object from stdin, returning `{}` when empty or TTY and warning on malformed input."""
    if sys.stdin is None or sys.stdin.isatty():
        return {}
    try:
        raw = sys.stdin.read().strip()
    except OSError as exc:
        warn_stderr("stdin", f"Failed to read hook payload: {exc}")
        return {}
    if not raw:
        return {}
    try:
        data = json.loads(raw)
    except json.JSONDecodeError as exc:
        warn_stderr("stdin", f"Invalid JSON hook payload: {exc}")
        return {}
    if not isinstance(data, dict):
        warn_stderr("stdin", f"Expected JSON object hook payload, got {type(data).__name__}")
        return {}
    return data


def detect_harness(payload: dict[str, Any], env: Mapping[str, str] | None = None) -> Harness:
    """Detect calling agent harness (`antigravity`, `claude`, or `cursor`)."""
    environ = env if env is not None else os.environ
    if "workspace_roots" in payload or "cursor_version" in payload:
        return Harness.CURSOR
    if any(
        key in payload
        for key in (
            "hookEventName",
            "workspacePaths",
            "toolCall",
            "continuationActive",
            "terminationReason",
            "artifactDirectoryPath",
            "transcriptPath",
        )
    ):
        return Harness.ANTIGRAVITY
    if (
        any(
            key in payload
            for key in (
                "hook_event_name",
                "tool_name",
                "tool_input",
                "stop_hook_active",
                "session_id",
                "transcript_path",
            )
        )
        or bool(environ.get(CLAUDE_PROJECT_DIR_ENV))
    ):
        return Harness.CLAUDE
    return Harness.ANTIGRAVITY


def detect_event(payload: dict[str, Any]) -> HookEvent:
    """Detect normalized lifecycle event (`post_tool_use`, `post_invocation`, `stop`, or `unknown`)."""
    raw_event = payload.get("hookEventName") or payload.get("hook_event_name")
    if isinstance(raw_event, str) and raw_event.strip():
        norm = re.sub(r"[^a-z]", "", raw_event.strip().lower())
        if norm == "posttooluse":
            return HookEvent.POST_TOOL_USE
        if norm == "postinvocation":
            return HookEvent.POST_INVOCATION
        if norm == "stop":
            return HookEvent.STOP
    if any(key in payload for key in ("toolCall", "tool_call", "tool_name", "toolName")):
        return HookEvent.POST_TOOL_USE
    if "invocationNum" in payload:
        return HookEvent.POST_INVOCATION
    if any(key in payload for key in ("terminationReason", "stop_hook_active", "continuationActive")):
        return HookEvent.STOP
    if "session_id" in payload and "transcript_path" in payload:
        return HookEvent.STOP
    return HookEvent.UNKNOWN


def resolve_workspace_root(payload: dict[str, Any], env: Mapping[str, str] | None = None) -> Path:
    """Resolve the active workspace repository root from payload fields or environment."""
    environ = env if env is not None else os.environ
    for key in ("workspacePaths", "workspace_paths", "workspace_roots"):
        paths = payload.get(key)
        if isinstance(paths, list) and paths and isinstance(paths[0], str):
            p = Path(paths[0])
            if p.exists():
                return find_repo_root(p)
    cwd_val = payload.get("cwd")
    if isinstance(cwd_val, str) and cwd_val:
        p = Path(cwd_val)
        if p.exists():
            return find_repo_root(p)
    claude_dir = environ.get(CLAUDE_PROJECT_DIR_ENV)
    if claude_dir:
        p = Path(claude_dir)
        if p.exists():
            return find_repo_root(p)
    return find_repo_root()


def extract_tool_info(payload: dict[str, Any]) -> tuple[str, dict[str, Any]]:
    """Extract normalized `(tool_name, args_dict)` from Antigravity, Cursor, or Claude payloads."""
    tool_call = payload.get("toolCall") or payload.get("tool_call")
    if isinstance(tool_call, dict):
        name = str(tool_call.get("name") or tool_call.get("toolName") or "")
        args = tool_call.get("args") or tool_call.get("arguments") or {}
        if isinstance(args, str):
            try:
                args = json.loads(args)
            except json.JSONDecodeError:
                args = {"raw": args}
        return name, args if isinstance(args, dict) else {}

    name = str(payload.get("tool_name") or payload.get("toolName") or "")
    args = payload.get("tool_input") or payload.get("args") or {}
    return name, args if isinstance(args, dict) else {}


def extract_candidate_file(payload: dict[str, Any]) -> str | None:
    """Extract edited file path from any supported harness tool payload."""
    _tool_name, args = extract_tool_info(payload)
    for key in FILE_ARG_KEYS:
        val = args.get(key)
        if isinstance(val, str) and val.strip():
            return val.strip()
    return None


def _uid_tag() -> str:
    if hasattr(os, "getuid"):
        return str(os.getuid())
    raw = os.environ.get("USERNAME") or os.environ.get("USER") or "user"
    return re.sub(r"[^A-Za-z0-9._-]", "_", raw)[:32] or "user"


def marker_path(payload: dict[str, Any], prefix: str = DEFAULT_MARKER_PREFIX) -> Path:
    """Return portable, UID-scoped temp marker path for a conversation."""
    conv_id = str(
        payload.get("conversationId")
        or payload.get("conversation_id")
        or payload.get("session_id")
        or "default"
    )
    safe_id = re.sub(r"[^A-Za-z0-9._-]", "_", conv_id)[:80] or "default"
    return Path(tempfile.gettempdir()) / f"{prefix}-{_uid_tag()}-{safe_id}.json"


def load_marker(marker: Path) -> dict[str, Any]:
    """Load JSON marker dict safely, warning and self-healing corrupt markers."""
    if not marker.exists():
        return {}
    try:
        data = json.loads(marker.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        warn_stderr("marker", f"Failed to load {marker.name}: {exc}")
        clear_marker(marker)
        return {}
    if not isinstance(data, dict):
        warn_stderr("marker", f"Expected JSON object in {marker.name}, got {type(data).__name__}")
        clear_marker(marker)
        return {}
    return data


def save_marker(marker: Path, data: dict[str, Any]) -> None:
    """Persist marker dict safely (unlinking when empty), warning on I/O failure."""
    has_code = bool(data.get(MARKER_CODE_VIOLATIONS_KEY))
    has_asset = bool(data.get(MARKER_ASSET_VERIFY_KEY) or data.get(MARKER_ASSET_CORRUPT_KEY))
    try:
        if has_code or has_asset:
            marker.write_text(json.dumps(data), encoding="utf-8")
        else:
            marker.unlink(missing_ok=True)
    except OSError as exc:
        warn_stderr("marker", f"Failed to save {marker.name}: {exc}")


def clear_marker(marker: Path) -> None:
    """Remove marker file safely, warning on I/O failure."""
    try:
        marker.unlink(missing_ok=True)
    except OSError as exc:
        warn_stderr("marker", f"Failed to remove {marker.name}: {exc}")
