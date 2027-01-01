#!/usr/bin/env python3
"""Asset provenance fast-skip, prompt-capture, and audit-message helpers.

Lifecycle routing and harness adaptation live in `scripts/hook.py` (backed by
shared helpers in `scripts/harness.py`).
"""

from __future__ import annotations

from pathlib import Path
import re
import sys
from typing import Any

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

from harness import SHELL_EXEC_TOOLS, extract_tool_info, find_repo_root  # noqa: E402, F401

SAFE_COMMAND_RE = re.compile(
    r"^(?:"
    r"git\s+(?:status|diff|log|show|grep|branch|rev-parse|ls-files|remote|config)\b"
    r"|ls\b|pwd\b|which\b|command\s+-v\b|head\b|tail\b|cat\b|wc\b"
    r"|rg\b|grep\b|find\b"
    r"|(?:uv\s+run\s+|python3?\s+-m\s+)?pytest\b"
    r"|make\s+(?:test|typecheck|lint|check|lint-skills|lint-code|test-all)\b"
    r"|npm\s+(?:test|run\s+(?:test|typecheck|lint|check))\b"
    r"|npx\s+(?:vitest|tsc)\b"
    r")"
)
SHELL_CHAIN_CHARS = ("&&", "||", ";", "|", ">", ">>", "`", "$(", "\n")


def is_benign_shell_command(command: str) -> bool:
    """Return True if a single shell command is clearly read-only / test / lint."""
    stripped = command.strip()
    if not stripped:
        return True
    if any(token in stripped for token in SHELL_CHAIN_CHARS):
        return False
    return bool(SAFE_COMMAND_RE.match(stripped))


def should_fast_skip(tool_name: str, tool_args: dict[str, Any]) -> bool:
    """Skip expensive git/asset scans for benign shell test/read commands."""
    if tool_name in SHELL_EXEC_TOOLS:
        cmd = str(
            tool_args.get("CommandLine")
            or tool_args.get("command")
            or tool_args.get("cmd")
            or ""
        )
        return is_benign_shell_command(cmd)
    return False


def extract_prompt_hint(tool_name: str, tool_args: dict[str, Any]) -> str | None:
    """Capture any prompt, subagent brief, or media-generation command snippet."""
    nested = tool_args.get("Arguments")
    search_dicts = [tool_args]
    if isinstance(nested, dict):
        search_dicts.append(nested)

    for mapping in search_dicts:
        for key in ("prompt", "Prompt", "brief", "Message", "description", "query"):
            val = mapping.get(key)
            if isinstance(val, str) and val.strip():
                snippet = val.strip().replace("\n", " ")
                if len(snippet) > 280:
                    snippet = snippet[:277] + "..."
                return f"{tool_name}.{key}: {snippet}"

    if tool_name in SHELL_EXEC_TOOLS:
        cmd = str(tool_args.get("CommandLine") or tool_args.get("command") or "").strip()
        if cmd:
            if len(cmd) > 200:
                cmd = cmd[:197] + "..."
            return f"{tool_name}: {cmd}"
    return None


def format_violation_message(
    verify: dict[str, Any],
    *,
    prompt_hint: str | None = None,
) -> str:
    """Build concise, actionable guidance referencing MCP tools and graduation moves."""
    parts: list[str] = ["[ASSET PROVENANCE AUDIT REQUIRED]"]

    unlogged = verify.get("unlogged", [])
    orphans = verify.get("orphan_entries", [])
    candidates = verify.get("graduation_candidates", [])

    if unlogged:
        preview = ", ".join(f"`{p}`" for p in unlogged[:8])
        extra = f" (+{len(unlogged) - 8} more)" if len(unlogged) > 8 else ""
        parts.append(f"Unlogged asset files on disk: {preview}{extra}.")

    if orphans:
        preview = ", ".join(f"`{p}`" for p in orphans[:8])
        extra = f" (+{len(orphans) - 8} more)" if len(orphans) > 8 else ""
        parts.append(f"Orphan active ledger entries (missing on disk): {preview}{extra}.")

    if candidates:
        cand_strs = []
        for c in candidates[:4]:
            matches = ", ".join(c["matching_ledger_paths"])
            cand_strs.append(f"`{matches}` -> `{c['unlogged_path']}`")
        parts.append(
            "Matching SHA-256 graduation/move candidates detected: "
            + "; ".join(cand_strs)
            + ". Call `move_asset_provenance` (or `scripts/ledger.py move`) to preserve earlier steps."
        )

    if prompt_hint:
        parts.append(
            f"Captured intermediate tool context (preserve verbatim in AI `prompt` steps if applicable): `{prompt_hint}`"
        )

    parts.append(
        "Resolve via `log_asset_provenance` / `move_asset_provenance` MCP tools (or `scripts/ledger.py log|move`) in `docs/assets_ledger.json`."
    )
    return " ".join(parts)
