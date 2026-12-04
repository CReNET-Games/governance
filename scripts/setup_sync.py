#!/usr/bin/env python3
"""Synchronize global MCP configs, fenced repo files, and governance opt-outs for setup.sh."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

FENCE_START = "# >>> crenet-governance >>>"
FENCE_END = "# <<< crenet-governance <<<"

AI_IGNORE_SYMLINKS = frozenset(
    {
        ".geminiignore",
        ".aiexclude",
        ".cursorignore",
        ".claudeignore",
        ".clineignore",
        ".rooignore",
        ".aiderignore",
        ".codeiumignore",
        ".rgignore",
    }
)

LEGACY_GITIGNORE_EXACT = frozenset(
    {
        "# Crenet Governance Symlinks (Managed via ./governance/setup.sh)",
        ".agents/rules/governance",
        ".agents/hooks.json",
        ".agents/plugins/crenet-governance",
        ".claude/",
        ".mcp.json",
        ".claude/hooks/check_assets.sh",
        ".claude/settings.json",
    }
)


def _read_json_object(cfg_path: Path) -> dict | None:
    """Read a JSON object from `cfg_path`, or return None when absent/blank."""
    if not cfg_path.exists():
        return None
    raw = cfg_path.read_text(encoding="utf-8").strip()
    if not raw:
        return {}
    data = json.loads(raw)
    if not isinstance(data, dict):
        raise TypeError(f"Expected JSON object in {cfg_path}")
    return data


def sync_global_mcp_configs(mode: str, launcher_path: str, home: Path) -> list[str]:
    """Install or uninstall the global `crenet-governance` MCP registration across clients."""
    targets = [
        (
            "Antigravity",
            home / ".gemini" / "config" / "mcp_config.json",
            {"command": launcher_path, "args": []},
            True,
        ),
        (
            "Cursor",
            home / ".cursor" / "mcp.json",
            {"command": launcher_path, "args": []},
            True,
        ),
        (
            "Claude Code",
            home / ".claude.json",
            {"type": "stdio", "command": launcher_path, "args": []},
            False,
        ),
    ]
    messages: list[str] = []

    for label, cfg_path, entry, always_create in targets:
        if mode == "install":
            if not always_create and not cfg_path.exists() and not (home / ".claude").exists():
                continue
            data = _read_json_object(cfg_path)
            if data is None:
                data = {}
            servers = data.get("mcpServers")
            if servers is None:
                servers = {}
            elif not isinstance(servers, dict):
                raise TypeError(f"Expected 'mcpServers' object in {cfg_path}")
            servers["crenet-governance"] = entry
            data["mcpServers"] = servers
            cfg_path.parent.mkdir(parents=True, exist_ok=True)
            cfg_path.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
            messages.append(f"✔ Registered crenet-governance MCP in {label} ({cfg_path})")
        elif mode == "uninstall":
            if not cfg_path.exists():
                continue
            raw = cfg_path.read_text(encoding="utf-8").strip()
            if not raw:
                continue
            data = _read_json_object(cfg_path)
            assert data is not None
            servers = data.get("mcpServers")
            if isinstance(servers, dict) and "crenet-governance" in servers:
                servers.pop("crenet-governance", None)
                data["mcpServers"] = servers
                cfg_path.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
                messages.append(f"✔ Removed crenet-governance MCP from {label} ({cfg_path})")

    return messages


def sync_fenced_gitignore(gi_path: Path, mode: str, entries: list[str]) -> None:
    """Update or strip the fenced crenet-governance section and legacy entries in `.gitignore`."""
    lines = gi_path.read_text(encoding="utf-8").splitlines() if gi_path.exists() else []
    out: list[str] = []
    inside_fence = False

    for line in lines:
        stripped = line.strip()
        if stripped == FENCE_START:
            inside_fence = True
            continue
        if stripped == FENCE_END:
            inside_fence = False
            continue
        if inside_fence:
            continue
        if (
            stripped in LEGACY_GITIGNORE_EXACT
            or stripped.startswith((".agents/skills/", ".claude/skills/"))
            or stripped in AI_IGNORE_SYMLINKS
        ):
            continue
        out.append(line)

    while out and not out[-1].strip():
        out.pop()

    if mode == "install" and entries:
        if out:
            out.append("")
        out.append(FENCE_START)
        out.extend(entries)
        out.append(FENCE_END)

    gi_path.write_text("\n".join(out) + ("\n" if out else ""), encoding="utf-8")


def disable_asset_provenance(cfg_path: Path) -> None:
    """Set `asset_provenance: false` in the parent repo `.crenet-governance.json` file."""
    data = _read_json_object(cfg_path)
    if data is None:
        data = {}
    data["asset_provenance"] = False
    cfg_path.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")



def build_parser() -> argparse.ArgumentParser:
    """Build the CLI parser for `setup.sh` synchronization subcommands."""
    parser = argparse.ArgumentParser(description="Setup synchronization helpers for setup.sh.")
    sub = parser.add_subparsers(dest="subcommand", required=True)

    p_mcp = sub.add_parser("mcp-configs", help="Sync global crenet-governance MCP configs.")
    p_mcp.add_argument("mode", choices=["install", "uninstall"])
    p_mcp.add_argument("launcher_path")
    p_mcp.add_argument("home", type=Path)

    p_gi = sub.add_parser("gitignore", help="Sync fenced entries in .gitignore.")
    p_gi.add_argument("gi_path", type=Path)
    p_gi.add_argument("mode", choices=["install", "uninstall"])
    p_gi.add_argument("entries", nargs="*")

    p_opt = sub.add_parser("opt-out", help="Set asset_provenance=false in .crenet-governance.json.")
    p_opt.add_argument("cfg_path", type=Path)

    return parser


def main(argv: list[str] | None = None) -> int:
    """CLI entrypoint for `setup_sync.py`."""
    args = build_parser().parse_args(argv)

    if args.subcommand == "mcp-configs":
        for msg in sync_global_mcp_configs(args.mode, args.launcher_path, args.home):
            print(msg)
        return 0

    if args.subcommand == "gitignore":
        sync_fenced_gitignore(args.gi_path, args.mode, args.entries)
        return 0

    if args.subcommand == "opt-out":
        disable_asset_provenance(args.cfg_path)
        return 0

    return 1


if __name__ == "__main__":
    sys.exit(main())
