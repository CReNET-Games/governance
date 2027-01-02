#!/usr/bin/env python3
"""Synchronize global MCP configs, fenced repo files, and governance opt-outs for setup.sh."""

from __future__ import annotations

import argparse
from enum import StrEnum
import json
import sys
from pathlib import Path

MCP_SERVER_NAME = "crenet-governance"
MCP_SERVERS_KEY = "mcpServers"
MCP_COMMAND_KEY = "command"
MCP_ARGS_KEY = "args"
MCP_TYPE_KEY = "type"
MCP_TYPE_STDIO = "stdio"
ASSET_PROVENANCE_KEY = "asset_provenance"
AGENTS_SECTION_HEADER = "## Studio Governance Standards"
AGENTS_INHERIT_FRAGMENT = "inherits global Crenet Games standards"
AGENTS_RULES_PATH_FRAGMENT = ".agents/rules/governance/"


class SyncMode(StrEnum):
    """Sync operation mode for setup.sh helpers."""

    INSTALL = "install"
    UNINSTALL = "uninstall"


class SyncSubcommand(StrEnum):
    """CLI subcommands exposed by `setup_sync.py`."""

    MCP_CONFIGS = "mcp-configs"
    GITIGNORE = "gitignore"
    AGENTS_MD = "agents-md"
    OPT_OUT = "opt-out"
    AIIGNORE = "aiignore"


class SyncResult(StrEnum):
    """Status strings reported by file-sync helpers."""

    CREATED = "created"
    UPDATED = "updated"
    CLEANED = "cleaned"
    ABSENT = "absent"

FENCE_START = "# >>> crenet-governance >>>"
FENCE_END = "# <<< crenet-governance <<<"
AGENTS_START = "<!-- Crenet Governance Rules -->"
AGENTS_END = "<!-- /Crenet Governance Rules -->"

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
        ".agents/hook.py",
        ".agents/plugins/crenet-governance",
        ".claude/",
        ".mcp.json",
        ".claude/hooks/check_assets.sh",
        ".claude/hooks/hook.py",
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
            {MCP_COMMAND_KEY: launcher_path, MCP_ARGS_KEY: []},
            True,
        ),
        (
            "Cursor",
            home / ".cursor" / "mcp.json",
            {MCP_COMMAND_KEY: launcher_path, MCP_ARGS_KEY: []},
            True,
        ),
        (
            "Claude Code",
            home / ".claude.json",
            {MCP_TYPE_KEY: MCP_TYPE_STDIO, MCP_COMMAND_KEY: launcher_path, MCP_ARGS_KEY: []},
            False,
        ),
    ]
    messages: list[str] = []

    for label, cfg_path, entry, always_create in targets:
        if mode == SyncMode.INSTALL:
            if not always_create and not cfg_path.exists() and not (home / ".claude").exists():
                continue
            data = _read_json_object(cfg_path)
            if data is None:
                data = {}
            servers = data.get(MCP_SERVERS_KEY)
            if servers is None:
                servers = {}
            elif not isinstance(servers, dict):
                raise TypeError(f"Expected '{MCP_SERVERS_KEY}' object in {cfg_path}")
            servers[MCP_SERVER_NAME] = entry
            data[MCP_SERVERS_KEY] = servers
            cfg_path.parent.mkdir(parents=True, exist_ok=True)
            cfg_path.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
            messages.append(f"✔ Registered {MCP_SERVER_NAME} MCP in {label} ({cfg_path})")
        elif mode == SyncMode.UNINSTALL:
            if not cfg_path.exists():
                continue
            raw = cfg_path.read_text(encoding="utf-8").strip()
            if not raw:
                continue
            data = _read_json_object(cfg_path)
            assert data is not None
            servers = data.get(MCP_SERVERS_KEY)
            if isinstance(servers, dict) and MCP_SERVER_NAME in servers:
                servers.pop(MCP_SERVER_NAME, None)
                data[MCP_SERVERS_KEY] = servers
                cfg_path.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
                messages.append(f"✔ Removed {MCP_SERVER_NAME} MCP from {label} ({cfg_path})")

    return messages


def sync_fenced_gitignore(gi_path: Path, mode: str, entries: list[str]) -> None:
    """Update or strip the fenced crenet-governance section and legacy entries in `.gitignore`."""
    lines = gi_path.read_text(encoding="utf-8").splitlines() if gi_path.exists() else []
    out: list[str] = []
    inside_fence = False
    managed_set = {e.strip() for e in entries if e.strip() and not e.strip().startswith("#")}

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
            or stripped in managed_set
        ):
            continue
        out.append(line)

    while out and not out[-1].strip():
        out.pop()

    if mode == SyncMode.INSTALL and entries:
        if out:
            out.append("")
        out.append(FENCE_START)
        out.extend(entries)
        out.append(FENCE_END)

    gi_path.write_text("\n".join(out) + ("\n" if out else ""), encoding="utf-8")


def sync_fenced_agents_md(agents_path: Path, mode: str, rules_dir: Path) -> str | None:
    """Update or remove the fenced Studio Governance Standards block in `AGENTS.md`."""
    if not agents_path.exists():
        if mode == SyncMode.UNINSTALL:
            return None
        lines = [
            "# Project Agent Guidelines",
            "",
            "This repository uses Crenet Games governance standards.",
            "",
            "## Project-Specific Guidelines",
            "Add game-specific directives and rules below.",
        ]
        created = True
    else:
        lines = agents_path.read_text(encoding="utf-8").splitlines()
        created = False

    out: list[str] = []
    inside_fence = False
    inside_legacy = False

    for line in lines:
        s = line.strip()
        if s == AGENTS_START:
            inside_fence = True
            inside_legacy = False
            continue
        if s == AGENTS_END:
            inside_fence = False
            inside_legacy = False
            continue
        if inside_fence and not inside_legacy:
            continue
        if inside_legacy:
            if (
                s == AGENTS_SECTION_HEADER
                or AGENTS_INHERIT_FRAGMENT in s
                or AGENTS_RULES_PATH_FRAGMENT in s
                or not s
            ):
                continue
            inside_fence = False
            inside_legacy = False
        if (
            s == AGENTS_SECTION_HEADER
            or AGENTS_INHERIT_FRAGMENT in s
            or AGENTS_RULES_PATH_FRAGMENT in s
        ):
            continue
        out.append(line)

    while out and not out[-1].strip():
        out.pop()

    if mode == SyncMode.INSTALL:
        rule_files = sorted(rules_dir.glob("*.md")) if rules_dir.is_dir() else []
        block = [
            AGENTS_START,
            AGENTS_SECTION_HEADER,
            f"This project {AGENTS_INHERIT_FRAGMENT} from the `governance` submodule:",
        ]
        for rf in rule_files:
            block.append(f"- @[{rf.stem}]({AGENTS_RULES_PATH_FRAGMENT}{rf.name})")
        block.append(AGENTS_END)
        if out:
            out.append("")
        out.extend(block)

    agents_path.write_text("\n".join(out) + ("\n" if out else ""), encoding="utf-8")
    return SyncResult.CREATED if created else SyncResult.UPDATED


def disable_asset_provenance(cfg_path: Path) -> None:
    """Set `asset_provenance: false` in the parent repo `.crenet-governance.json` file."""
    data = _read_json_object(cfg_path)
    if data is None:
        data = {}
    data[ASSET_PROVENANCE_KEY] = False
    cfg_path.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")


def sync_fenced_aiignore(target: Path, template: Path, mode: str = SyncMode.INSTALL) -> str:
    """Create, refresh, or strip fenced crenet-governance `.aiignore` rules while keeping custom ones."""
    if mode == SyncMode.UNINSTALL:
        if not target.exists():
            return SyncResult.ABSENT
        cur_lines = target.read_text(encoding="utf-8").splitlines()
        out_u: list[str] = []
        inside = False
        for line in cur_lines:
            s = line.strip()
            if s == FENCE_START:
                inside = True
                continue
            if s == FENCE_END:
                inside = False
                continue
            if not inside:
                out_u.append(line)
        while out_u and not out_u[-1].strip():
            out_u.pop()
        target.write_text("\n".join(out_u) + ("\n" if out_u else ""), encoding="utf-8")
        return SyncResult.CLEANED

    if not target.exists():
        target.write_bytes(template.read_bytes())
        return SyncResult.CREATED

    tpl_lines = template.read_text(encoding="utf-8").splitlines()
    if FENCE_START in tpl_lines and FENCE_END in tpl_lines:
        s_idx = tpl_lines.index(FENCE_START)
        e_idx = tpl_lines.index(FENCE_END, s_idx + 1)
        header_default = tpl_lines[:s_idx]
        fenced_inner = tpl_lines[s_idx + 1 : e_idx]
        fenced_block = tpl_lines[s_idx : e_idx + 1]
    else:
        header_default = []
        fenced_inner = [ln for ln in tpl_lines if ln.strip()]
        fenced_block = [FENCE_START, *tpl_lines, FENCE_END]

    managed_rules = {
        ln.strip() for ln in fenced_inner if ln.strip() and not ln.strip().startswith("#")
    } | {"*.pyc"}

    cur_lines = target.read_text(encoding="utf-8").splitlines()
    stripped_lines: list[str] = []
    inside_fence = False
    for line in cur_lines:
        s = line.strip()
        if s == FENCE_START:
            inside_fence = True
            continue
        if s == FENCE_END:
            inside_fence = False
            continue
        if not inside_fence:
            stripped_lines.append(line)

    paragraphs: list[list[str]] = []
    buf: list[str] = []
    for line in stripped_lines:
        if not line.strip():
            if buf:
                paragraphs.append(buf)
                buf = []
        else:
            buf.append(line)
    if buf:
        paragraphs.append(buf)

    if paragraphs and all(ln.lstrip().startswith("#") for ln in paragraphs[0]):
        header_block = paragraphs[0]
        body_paragraphs = paragraphs[1:]
    else:
        header_block = [ln for ln in header_default if ln.strip()]
        body_paragraphs = paragraphs

    custom_paragraphs: list[list[str]] = []
    for para in body_paragraphs:
        kept_comments: list[str] = []
        kept_rules: list[str] = []
        for ln in para:
            s = ln.strip()
            if s.startswith("#"):
                kept_comments.append(ln)
            elif s not in managed_rules:
                kept_rules.append(ln)
        if kept_rules:
            custom_paragraphs.append([*kept_comments, *kept_rules])

    out: list[str] = []
    if header_block:
        out.extend(header_block)
    for para in custom_paragraphs:
        if out:
            out.append("")
        out.extend(para)
    if out:
        out.append("")
    out.extend(fenced_block)

    target.write_text("\n".join(out) + "\n", encoding="utf-8")
    return SyncResult.UPDATED


def build_parser() -> argparse.ArgumentParser:
    """Build the CLI parser for `setup.sh` synchronization subcommands."""
    parser = argparse.ArgumentParser(description="Setup synchronization helpers for setup.sh.")
    sub = parser.add_subparsers(dest="subcommand", required=True)
    mode_choices = [m.value for m in SyncMode]

    p_mcp = sub.add_parser(SyncSubcommand.MCP_CONFIGS, help="Sync global crenet-governance MCP configs.")
    p_mcp.add_argument("mode", choices=mode_choices)
    p_mcp.add_argument("launcher_path")
    p_mcp.add_argument("home", type=Path)

    p_gi = sub.add_parser(SyncSubcommand.GITIGNORE, help="Sync fenced entries in .gitignore.")
    p_gi.add_argument("gi_path", type=Path)
    p_gi.add_argument("mode", choices=mode_choices)
    p_gi.add_argument("entries", nargs="*")

    p_ag = sub.add_parser(SyncSubcommand.AGENTS_MD, help="Sync fenced rule index in AGENTS.md.")
    p_ag.add_argument("agents_path", type=Path)
    p_ag.add_argument("mode", choices=mode_choices)
    p_ag.add_argument("rules_dir", type=Path)

    p_opt = sub.add_parser(SyncSubcommand.OPT_OUT, help="Set asset_provenance=false in .crenet-governance.json.")
    p_opt.add_argument("cfg_path", type=Path)

    p_ai = sub.add_parser(SyncSubcommand.AIIGNORE, help="Sync fenced crenet-governance rules in .aiignore.")
    p_ai.add_argument("target", type=Path)
    p_ai.add_argument("template", type=Path)
    p_ai.add_argument("mode", nargs="?", choices=mode_choices, default=SyncMode.INSTALL.value)

    return parser


def main(argv: list[str] | None = None) -> int:
    """CLI entrypoint for `setup_sync.py`."""
    args = build_parser().parse_args(argv)

    if args.subcommand == SyncSubcommand.MCP_CONFIGS:
        for msg in sync_global_mcp_configs(args.mode, args.launcher_path, args.home):
            print(msg)
        return 0

    if args.subcommand == SyncSubcommand.GITIGNORE:
        sync_fenced_gitignore(args.gi_path, args.mode, args.entries)
        return 0

    if args.subcommand == SyncSubcommand.AGENTS_MD:
        status = sync_fenced_agents_md(args.agents_path, args.mode, args.rules_dir)
        if status is not None:
            print(status)
        return 0

    if args.subcommand == SyncSubcommand.OPT_OUT:
        disable_asset_provenance(args.cfg_path)
        return 0

    if args.subcommand == SyncSubcommand.AIIGNORE:
        print(sync_fenced_aiignore(args.target, args.template, mode=args.mode))
        return 0

    return 1


if __name__ == "__main__":
    sys.exit(main())
