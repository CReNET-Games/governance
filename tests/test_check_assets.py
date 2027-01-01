"""Unit tests for scripts/check_assets.py helpers and scripts/harness.py core primitives."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "../scripts")))

import check_assets  # noqa: E402
import harness  # noqa: E402


@pytest.fixture
def repo_with_git(tmp_path: Path) -> Path:
    repo = tmp_path / "proj"
    repo.mkdir()
    subprocess.run(["git", "init"], cwd=repo, check=True, capture_output=True)
    subprocess.run(["git", "config", "user.email", "dev@crenet.games"], cwd=repo, check=True)
    subprocess.run(["git", "config", "user.name", "Dev"], cwd=repo, check=True)
    subprocess.run(["git", "config", "commit.gpgsign", "false"], cwd=repo, check=True)
    (repo / "README.md").write_text("# Test\n", encoding="utf-8")
    subprocess.run(["git", "add", "."], cwd=repo, check=True, capture_output=True)
    subprocess.run(["git", "commit", "-m", "init"], cwd=repo, check=True, capture_output=True)
    return repo


@pytest.mark.parametrize(
    ("command", "expected_benign"),
    [
        ("git status", True),
        ("git diff --stat", True),
        ("pytest -m 'not llm_eval' -v", True),
        ("uv run pytest -v", True),
        ("make test", True),
        ("make lint-code", True),
        ("rg handle_stop scripts/", True),
        ("python3 generate_art.py", False),
        ("cp a.png b.png", False),
        ("git status && cp a.png b.png", False),
        ("ls > out.png", False),
    ],
)
def test_benign_shell_command_fast_skip(command: str, expected_benign: bool):
    assert check_assets.is_benign_shell_command(command) is expected_benign


def test_extract_tool_info_handles_json_string_args():
    name, args = harness.extract_tool_info(
        {"toolCall": {"name": "create_file", "args": json.dumps({"AbsolutePath": "/tmp/a.ts"})}}
    )
    assert name == "create_file"
    assert args == {"AbsolutePath": "/tmp/a.ts"}
    assert harness.extract_candidate_file(
        {"toolCall": {"name": "create_file", "args": json.dumps({"AbsolutePath": "/tmp/a.ts"})}}
    ) == "/tmp/a.ts"


def test_extract_prompt_hint_and_format_message():
    hint = check_assets.extract_prompt_hint(
        "generate_image",
        {"Prompt": "Dark biomechanical corridor with cyan glow"},
    )
    assert hint is not None and "Dark biomechanical corridor" in hint
    msg = check_assets.format_violation_message(
        {"ok": False, "unlogged": ["artifacts/draft.png"], "orphan_entries": [], "graduation_candidates": []},
        prompt_hint=hint,
    )
    assert "artifacts/draft.png" in msg
    assert "log_asset_provenance" in msg


def test_load_governance_config_is_index_aware(repo_with_git: Path):
    cfg = repo_with_git / ".crenet-governance.json"
    cfg.write_text('{"code_validations": false}\n', encoding="utf-8")
    # Unstaged working-tree opt-out must NOT apply when reading staged config
    assert harness.load_governance_config(repo_with_git, staged={}) == {}
    # Working-tree read sees it
    assert harness.load_governance_config(repo_with_git) == {"code_validations": False}
    # Once staged, staged read sees it
    subprocess.run(["git", "add", ".crenet-governance.json"], cwd=repo_with_git, check=True)
    assert harness.load_governance_config(repo_with_git, staged={".crenet-governance.json": "A"}) == {
        "code_validations": False
    }


def test_marker_path_is_uid_scoped_and_portable():
    p = harness.marker_path({"conversationId": "conv/1"})
    assert "conv_1" in p.name
    assert p.parent.exists()
