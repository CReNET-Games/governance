"""Unit tests for scripts/harness.py and scripts/ledger.py config overrides."""

from __future__ import annotations

import io
import json
from pathlib import Path
import subprocess
import sys
import tempfile

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT / "scripts"))

import harness  # noqa: E402
import ledger  # noqa: E402


@pytest.fixture
def git_repo(tmp_path: Path) -> Path:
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


# ---------------------------------------------------------------------------
# Section 1: Commit 2 helpers (repo, git, config, diff, ledger override)
# ---------------------------------------------------------------------------


def test_find_repo_root_variants(tmp_path: Path):
    repo_root = tmp_path / "with_git"
    nested_git = repo_root / "a" / "b"
    nested_git.mkdir(parents=True)
    (repo_root / ".git").mkdir()
    assert harness.find_repo_root(nested_git) == repo_root.resolve()

    ledger_root = tmp_path / "with_ledger"
    nested_ledger = ledger_root / "assets" / "ui"
    nested_ledger.mkdir(parents=True)
    (ledger_root / "docs").mkdir()
    (ledger_root / "docs" / "assets_ledger.json").write_text('{"version":2,"assets":{}}', encoding="utf-8")
    assert harness.find_repo_root(nested_ledger) == ledger_root.resolve()

    plain = tmp_path / "plain"
    plain.mkdir()
    assert harness.find_repo_root(plain) == plain.resolve()


def test_run_git_cmd_handles_binary_output(git_repo: Path):
    img = git_repo / "sprite.png"
    img.write_bytes(b"\x89PNG\r\n\x1a\n")
    subprocess.run(["git", "add", "sprite.png"], cwd=git_repo, check=True)
    res = harness.run_git_cmd(["diff", "--cached"], git_repo)
    assert res.returncode == 0
    assert "sprite.png" in res.stdout


def test_load_governance_config_working_tree_and_index_modes(
    git_repo: Path, capsys: pytest.CaptureFixture[str]
):
    assert harness.load_governance_config(None) == {}
    assert harness.load_governance_config(git_repo) == {}

    cfg = git_repo / ".crenet-governance.json"
    cfg.write_text("{bad json", encoding="utf-8")
    with pytest.raises(ValueError, match="Invalid JSON"):
        harness.load_governance_config(git_repo)
    assert harness.load_governance_config(git_repo, strict=False) == {}
    assert "Invalid JSON" in capsys.readouterr().err

    cfg.write_text("[1, 2]", encoding="utf-8")
    with pytest.raises(ValueError, match="Expected JSON object"):
        harness.load_governance_config(git_repo)
    assert harness.load_governance_config(git_repo, strict=False) == {}
    assert "Expected JSON object" in capsys.readouterr().err

    cfg.write_text('{"code_validations": false}\n', encoding="utf-8")
    assert harness.load_governance_config(git_repo) == {"code_validations": False}
    assert harness.load_governance_config(git_repo, staged={}) == {}

    subprocess.run(["git", "add", ".crenet-governance.json"], cwd=git_repo, check=True)
    assert harness.load_governance_config(git_repo, staged={".crenet-governance.json": "A"}) == {
        "code_validations": False
    }
    assert harness.load_governance_config(git_repo, staged={".crenet-governance.json": "D"}) == {}

    subprocess.run(["git", "commit", "-m", "add cfg"], cwd=git_repo, check=True, capture_output=True)
    cfg.write_text('{"code_validations": true}\n', encoding="utf-8")
    assert harness.load_governance_config(git_repo, staged={}) == {"code_validations": False}


def test_compute_changed_new_lines_from_diff_cases():
    diff_u0 = """diff --git a/a.ts b/a.ts
--- a/a.ts
+++ b/a.ts
@@ -1,0 +2,2 @@
+line2
+line3
"""
    assert harness.compute_changed_new_lines_from_diff(diff_u0) == {2, 3}

    diff_u3 = """@@ -1,5 +1,5 @@
 ctx1
-old_line
+new_line
 ctx2
-deleted_only
 ctx3
"""
    assert harness.compute_changed_new_lines_from_diff(diff_u3) == {2}
    assert harness.compute_changed_new_lines_from_diff("@@ -2,1 +1,0 @@\n-removed\n") == set()


def test_compute_changed_lines_map_worktree_cached_and_renames(git_repo: Path):
    assert harness.compute_changed_lines_map(git_repo) == {}

    f = git_repo / "app.ts"
    f.write_text("export const a = 1;\nexport const b = 2;\nexport const c = 3;\nexport const d = 4;\n", encoding="utf-8")
    subprocess.run(["git", "add", "app.ts"], cwd=git_repo, check=True)
    subprocess.run(["git", "commit", "-m", "add app"], cwd=git_repo, check=True, capture_output=True)

    f.write_text("export const a = 1;\nexport const b = 20;\nexport const c = 3;\nexport const d = 4;\n", encoding="utf-8")
    assert harness.compute_changed_lines_map(git_repo, cached=False, paths=["app.ts"]) == {"app.ts": {2}}

    subprocess.run(["git", "add", "app.ts"], cwd=git_repo, check=True)
    assert harness.compute_changed_lines_map(git_repo, cached=True, paths=["app.ts"]) == {"app.ts": {2}}

    subprocess.run(["git", "mv", "app.ts", "renamed.ts"], cwd=git_repo, check=True)
    (git_repo / "renamed.ts").write_text(
        "export const a = 1;\nexport const b = 30;\nexport const c = 3;\nexport const d = 4;\n",
        encoding="utf-8",
    )
    subprocess.run(["git", "add", "renamed.ts"], cwd=git_repo, check=True)
    assert harness.compute_changed_lines_map(git_repo, cached=True) == {"renamed.ts": {2}}


def test_ledger_project_config_raw_json_override(tmp_path: Path):
    assert ledger.is_asset_provenance_enabled(tmp_path, raw_json_override='{"asset_provenance": false}') is False
    assert ledger.is_asset_provenance_enabled(tmp_path, raw_json_override="{}") is True
    with pytest.raises(ledger.LedgerCorruptError):
        ledger.get_project_config(tmp_path, raw_json_override="{")

