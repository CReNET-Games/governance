"""Unit tests for scripts/setup_sync.py."""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path

import pytest

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "../scripts")))

import setup_sync


def test_sync_global_mcp_configs_install_and_uninstall(tmp_path: Path):
    """Install creates/merges client MCP configs cleanly, skipping absent Claude Code dirs."""
    home = tmp_path / "home"
    agy_cfg = home / ".gemini" / "config" / "mcp_config.json"
    agy_cfg.parent.mkdir(parents=True)
    agy_cfg.write_text(json.dumps({"mcpServers": {"other": {"command": "x"}}}), encoding="utf-8")

    launcher = "/opt/crenet/scripts/run-mcp.sh"
    msgs = setup_sync.sync_global_mcp_configs("install", launcher, home)
    assert len(msgs) == 2
    assert any("Antigravity" in m for m in msgs)
    assert any("Cursor" in m for m in msgs)
    assert not (home / ".claude.json").exists()

    agy_data = json.loads(agy_cfg.read_text(encoding="utf-8"))
    assert agy_data["mcpServers"]["other"] == {"command": "x"}
    assert agy_data["mcpServers"]["crenet-governance"] == {"command": launcher, "args": []}

    # Uninstall removes only crenet-governance
    removed = setup_sync.sync_global_mcp_configs("uninstall", launcher, home)
    assert len(removed) == 2
    assert json.loads(agy_cfg.read_text(encoding="utf-8"))["mcpServers"] == {
        "other": {"command": "x"}
    }


def test_sync_global_mcp_configs_registers_existing_claude_dir(tmp_path: Path):
    """Claude Code config is written when ~/.claude exists and cleaned on uninstall."""
    home = tmp_path / "home"
    (home / ".claude").mkdir(parents=True)
    launcher = "/opt/crenet/scripts/run-mcp.sh"

    msgs = setup_sync.sync_global_mcp_configs("install", launcher, home)
    assert any("Claude Code" in m for m in msgs)
    claude_data = json.loads((home / ".claude.json").read_text(encoding="utf-8"))
    assert claude_data["mcpServers"]["crenet-governance"] == {
        "type": "stdio",
        "command": launcher,
        "args": [],
    }

    setup_sync.sync_global_mcp_configs("uninstall", launcher, home)
    assert "crenet-governance" not in json.loads(
        (home / ".claude.json").read_text(encoding="utf-8")
    )["mcpServers"]


def test_sync_global_mcp_configs_rejects_non_object_json(tmp_path: Path):
    """Malformed non-object MCP config raises TypeError instead of silently overwriting."""
    home = tmp_path / "home"
    agy_cfg = home / ".gemini" / "config" / "mcp_config.json"
    agy_cfg.parent.mkdir(parents=True)
    agy_cfg.write_text("[]\n", encoding="utf-8")

    with pytest.raises(TypeError, match="Expected JSON object"):
        setup_sync.sync_global_mcp_configs("install", "/bin/run.sh", home)


def test_sync_fenced_gitignore_prunes_legacy_and_uninstalls(tmp_path: Path):
    """Managed fence replaces legacy governance lines while keeping custom ignores."""
    gi = tmp_path / ".gitignore"
    gi.write_text(
        "dist/\n"
        "_deps/\n"
        ".agents/skills/stale-skill\n"
        ".claude/skills/stale-skill\n"
        ".mcp.json\n"
        ".geminiignore\n"
        "\n"
        "# >>> crenet-governance >>>\n"
        ".agents/rules/governance\n"
        "# <<< crenet-governance <<<\n",
        encoding="utf-8",
    )

    setup_sync.sync_fenced_gitignore(
        gi, "install", [".agents/rules/governance", ".agents/skills/new-skill", "_deps/"]
    )
    installed = gi.read_text(encoding="utf-8")
    assert "dist/" in installed
    assert installed.splitlines().count("_deps/") == 1
    assert "stale-skill" not in installed
    assert ".mcp.json" not in installed
    assert ".geminiignore" not in installed
    assert installed.count(setup_sync.FENCE_START) == 1
    assert ".agents/skills/new-skill" in installed

    setup_sync.sync_fenced_gitignore(gi, "uninstall", [])
    assert gi.read_text(encoding="utf-8") == "dist/\n"


def test_sync_fenced_agents_md_lifecycle(tmp_path: Path):
    """Handles missing AGENTS.md on uninstall, stub creation, legacy migration, and cleanup."""
    agents_md = tmp_path / "AGENTS.md"
    rules_dir = tmp_path / "rules"
    rules_dir.mkdir()
    (rules_dir / "code-standards.md").write_text("# Standards\n", encoding="utf-8")

    assert setup_sync.sync_fenced_agents_md(agents_md, "uninstall", rules_dir) is None
    assert not agents_md.exists()

    assert setup_sync.sync_fenced_agents_md(agents_md, "install", rules_dir) == "created"
    created_text = agents_md.read_text(encoding="utf-8")
    assert "- @[code-standards](.agents/rules/governance/code-standards.md)" in created_text

    # Pre-fenced legacy AGENTS.md is upgraded in place without losing custom rules
    agents_md.write_text(
        "# Repo Rules\n"
        "Keep custom instructions.\n"
        "\n"
        "## Studio Governance Standards\n"
        "This project inherits global Crenet Games standards:\n"
        "- @[old](.agents/rules/governance/old.md)\n",
        encoding="utf-8",
    )
    assert setup_sync.sync_fenced_agents_md(agents_md, "install", rules_dir) == "updated"
    upgraded = agents_md.read_text(encoding="utf-8")
    assert "Keep custom instructions." in upgraded
    assert "@[old]" not in upgraded
    assert "@[code-standards]" in upgraded

    assert setup_sync.sync_fenced_agents_md(agents_md, "uninstall", rules_dir) == "updated"
    assert agents_md.read_text(encoding="utf-8") == "# Repo Rules\nKeep custom instructions.\n"


def test_disable_asset_provenance_and_cli_dispatch(tmp_path: Path):
    """Creates or merges .crenet-governance.json without dropping unrelated opt-out keys."""
    cfg = tmp_path / ".crenet-governance.json"
    assert setup_sync.main(["opt-out", str(cfg)]) == 0
    assert json.loads(cfg.read_text(encoding="utf-8")) == {"asset_provenance": False}

    cfg.write_text(json.dumps({"coverage": False}) + "\n", encoding="utf-8")
    assert setup_sync.main(["opt-out", str(cfg)]) == 0
    assert json.loads(cfg.read_text(encoding="utf-8")) == {
        "coverage": False,
        "asset_provenance": False,
    }


def test_sync_fenced_aiignore_creates_deduplicates_and_refreshes(tmp_path: Path):
    """Creates missing .aiignore, deduplicates managed rules, and retains custom paragraphs."""
    template = tmp_path / "tpl.aiignore"
    template.write_text(
        "# Studio Ignore Header\n"
        "\n"
        "# >>> crenet-governance >>>\n"
        "node_modules/\n"
        "*.py[cod]\n"
        ".venv/\n"
        "# <<< crenet-governance <<<\n",
        encoding="utf-8",
    )

    fresh_target = tmp_path / "fresh.aiignore"
    assert setup_sync.sync_fenced_aiignore(fresh_target, template) == "created"
    assert fresh_target.read_text(encoding="utf-8") == template.read_text(encoding="utf-8")

    existing = tmp_path / "existing.aiignore"
    existing.write_text(
        "# Existing Header\n"
        "\n"
        "# Custom Runtime\n"
        "workspace/\n"
        "node_modules/\n"
        "\n"
        "# Managed-Only Paragraph\n"
        "*.pyc\n"
        ".venv/\n",
        encoding="utf-8",
    )
    assert setup_sync.main(["aiignore", str(existing), str(template)]) == 0
    synced = existing.read_text(encoding="utf-8")
    fence_pos = synced.index("# >>> crenet-governance >>>")
    assert "# Existing Header" in synced[:fence_pos]
    assert "# Custom Runtime" in synced[:fence_pos]
    assert "workspace/" in synced[:fence_pos]
    assert "# Managed-Only Paragraph" not in synced[:fence_pos]
    assert "*.pyc" not in synced.splitlines()
    assert synced.splitlines().count("node_modules/") == 1
    assert "*.py[cod]" in synced.splitlines()


def test_sync_fenced_aiignore_install_update_uninstall_and_cli(tmp_path: Path):
    """Covers uninstall/absent/install/update paths for sync_fenced_aiignore and CLI main."""
    tpl = tmp_path / "tpl.aiignore"
    tpl.write_text(
        f"{setup_sync.FENCE_START}\ndist/\nnode_modules/\n{setup_sync.FENCE_END}\n",
        encoding="utf-8",
    )
    target = tmp_path / ".aiignore"
    assert setup_sync.sync_fenced_aiignore(target, tpl, mode=setup_sync.SyncMode.UNINSTALL) == setup_sync.SyncResult.ABSENT
    assert setup_sync.main(["aiignore", str(target), str(tpl), "install"]) == 0
    assert target.exists()

    target.write_text(
        f"# Custom\nmy_custom/\n\n{tpl.read_text(encoding='utf-8')}",
        encoding="utf-8",
    )
    assert setup_sync.sync_fenced_aiignore(target, tpl, mode=setup_sync.SyncMode.INSTALL) == setup_sync.SyncResult.UPDATED
    assert "my_custom/" in target.read_text(encoding="utf-8")

    assert setup_sync.sync_fenced_aiignore(target, tpl, mode=setup_sync.SyncMode.UNINSTALL) == setup_sync.SyncResult.CLEANED
    cleaned = target.read_text(encoding="utf-8")
    assert "my_custom/" in cleaned
    assert setup_sync.FENCE_START not in cleaned
