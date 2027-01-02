"""Unit and CLI tests for scripts/commit_plan.py and `atomic_commit.py plan/next`."""

from __future__ import annotations

import json
from pathlib import Path
import subprocess
import sys

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT / "scripts"))

import atomic_commit  # noqa: E402
import commit_plan  # noqa: E402


@pytest.fixture
def plan_repo(tmp_path: Path) -> Path:
    repo = tmp_path / "plan_repo"
    repo.mkdir()
    subprocess.run(["git", "init"], cwd=repo, check=True, capture_output=True)
    subprocess.run(["git", "config", "user.email", "dev@crenet.games"], cwd=repo, check=True)
    subprocess.run(["git", "config", "user.name", "Dev"], cwd=repo, check=True)
    subprocess.run(["git", "config", "commit.gpgsign", "false"], cwd=repo, check=True)
    (repo / ".crenet-governance.json").write_text('{"coverage": false}\n', encoding="utf-8")
    subprocess.run(["git", "add", "."], cwd=repo, check=True, capture_output=True)
    subprocess.run(["git", "commit", "-m", "init"], cwd=repo, check=True, capture_output=True)
    return repo


def test_commit_plan_full_three_step_cli_lifecycle(plan_repo: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]):
    (plan_repo / "a.ts").write_text("export const A = 1;\n", encoding="utf-8")
    (plan_repo / "b.ts").write_text("import { A } from './a';\nexport const B = A + 1;\n", encoding="utf-8")
    (plan_repo / "c.ts").write_text("import { B } from './b';\nexport const C = B + 1;\n", encoding="utf-8")

    plan_file = tmp_path / "plan.json"
    plan_file.write_text(
        json.dumps(
            [
                {"message": "feat: add a", "files": ["a.ts"]},
                {"message": "feat: add b", "files": ["b.ts"]},
                {"message": "feat: add c", "files": ["c.ts"]},
            ]
        ),
        encoding="utf-8",
    )

    rc = atomic_commit.main(["--repo", str(plan_repo), "plan", "--set", str(plan_file), "--stage-first", "--skip-worktree"])
    assert rc == 0
    assert "Saved commit plan (3 step(s))" in capsys.readouterr().out

    # Step 1 -> commit a, stage b
    assert atomic_commit.main(["--repo", str(plan_repo), "next", "--skip-worktree"]) == 0
    out1 = capsys.readouterr().out
    assert "Committed 1/3" in out1 and "Staged 2/3" in out1

    # Step 2 -> commit b, stage c
    assert atomic_commit.main(["--repo", str(plan_repo), "next", "--skip-worktree"]) == 0
    out2 = capsys.readouterr().out
    assert "Committed 2/3" in out2 and "Staged 3/3" in out2

    # Step 3 -> commit c, complete & remove plan
    assert atomic_commit.main(["--repo", str(plan_repo), "next", "--skip-worktree"]) == 0
    out3 = capsys.readouterr().out
    assert "Committed 3/3" in out3 and "Commit plan complete." in out3
    assert not commit_plan.plan_file_path(plan_repo).exists()


def test_commit_plan_drift_guard_and_tail_replan(plan_repo: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]):
    (plan_repo / "a.ts").write_text("export const A = 1;\n", encoding="utf-8")
    (plan_repo / "b.ts").write_text("export const B = 2;\n", encoding="utf-8")
    (plan_repo / "c.ts").write_text("export const C = 3;\n", encoding="utf-8")

    plan_file = tmp_path / "plan.json"
    plan_file.write_text(
        json.dumps(
            [
                {"message": "feat: add a", "files": ["a.ts"]},
                {"message": "feat: add b", "files": ["b.ts"]},
                {"message": "feat: add c", "files": ["c.ts"]},
            ]
        ),
        encoding="utf-8",
    )
    assert atomic_commit.main(["--repo", str(plan_repo), "plan", "--set", str(plan_file), "--stage-first", "--skip-worktree"]) == 0
    capsys.readouterr()

    # 1. Modify later-phase file c.ts (step 3) while step 2 (b.ts) is upcoming -> fails open with warning
    (plan_repo / "c.ts").write_text("export const C = 999;\n", encoding="utf-8")
    rc_warn = atomic_commit.main(["--repo", str(plan_repo), "next", "--skip-worktree"])
    assert rc_warn == 0
    out_warn = capsys.readouterr().out
    assert "Committed 1/3" in out_warn
    assert "Staged 2/3" in out_warn
    assert "Later step file changed in working tree: c.ts (step 3)" in out_warn

    # 2. Now step 3 (c.ts) IS the upcoming phase -> fails closed without committing b.ts
    head_before_block = commit_plan.current_head_or_unborn(plan_repo)
    rc_block = atomic_commit.main(["--repo", str(plan_repo), "next", "--skip-worktree"])
    assert rc_block == 2
    err = capsys.readouterr().err
    assert "drift detected" in err
    assert "Upcoming step 3/3 file changed in working tree: c.ts" in err
    assert commit_plan.current_head_or_unborn(plan_repo) == head_before_block

    # 3. Replace plan with refreshed 2-step tail while keeping b.ts staged -> next resumes cleanly
    tail_file = tmp_path / "tail.json"
    tail_file.write_text(
        json.dumps(
            [
                {"message": "feat: add b", "files": ["b.ts"]},
                {"message": "feat: add c", "files": ["c.ts"]},
            ]
        ),
        encoding="utf-8",
    )
    assert atomic_commit.main(["--repo", str(plan_repo), "plan", "--set", str(tail_file), "--skip-worktree"]) == 0
    assert atomic_commit.main(["--repo", str(plan_repo), "next", "--skip-worktree"]) == 0
    assert atomic_commit.main(["--repo", str(plan_repo), "next", "--skip-worktree"]) == 0
    assert not commit_plan.plan_file_path(plan_repo).exists()


def test_commit_plan_show_and_clear(plan_repo: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]):
    (plan_repo / "x.ts").write_text("export const X = 1;\n", encoding="utf-8")
    plan_file = tmp_path / "plan.json"
    plan_file.write_text(json.dumps([{"message": "feat: add x", "files": ["x.ts"]}]), encoding="utf-8")

    assert atomic_commit.main(["--repo", str(plan_repo), "plan"]) == 0
    assert "No active commit plan." in capsys.readouterr().out

    assert atomic_commit.main(["--repo", str(plan_repo), "plan", "--set", str(plan_file)]) == 0
    capsys.readouterr()

    assert atomic_commit.main(["--repo", str(plan_repo), "plan"]) == 0
    assert "Active commit plan (1 step(s)" in capsys.readouterr().out

    assert atomic_commit.main(["--repo", str(plan_repo), "plan", "--clear"]) == 0
    assert "Cleared commit plan." in capsys.readouterr().out


def test_commit_plan_supports_manual_git_commit_before_git_next(
    plan_repo: Path,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
):
    (plan_repo / "a.ts").write_text("export const A = 1;\n", encoding="utf-8")
    (plan_repo / "b.ts").write_text("export const B = 2;\n", encoding="utf-8")
    (plan_repo / "c.ts").write_text("export const C = 3;\n", encoding="utf-8")

    plan_file = tmp_path / "manual.json"
    plan_file.write_text(
        json.dumps(
            [
                {"message": "feat: add a", "files": ["a.ts"]},
                {"message": "feat: add b", "files": ["b.ts"]},
                {"message": "feat: add c", "files": ["c.ts"]},
            ]
        ),
        encoding="utf-8",
    )

    assert atomic_commit.main(["--repo", str(plan_repo), "plan", "--set", str(plan_file), "--stage-first", "--skip-worktree"]) == 0
    capsys.readouterr()

    # 1. Clean manual `git commit` on Step 1 -> `next` recognizes it without double-committing
    subprocess.run(["git", "commit", "-m", "feat: custom manual commit for a"], cwd=plan_repo, check=True, capture_output=True)
    manual_sha = commit_plan.current_head_or_unborn(plan_repo)
    assert atomic_commit.main(["--repo", str(plan_repo), "next", "--skip-worktree"]) == 0
    out1 = capsys.readouterr().out
    assert "Committed 1/3" in out1
    assert "feat: custom manual commit for a" in out1
    assert "Staged 2/3" in out1
    assert commit_plan.current_head_or_unborn(plan_repo) == manual_sha

    # 2. Modified staged content manually committed on Step 2 -> fails closed unless --allow-staged-edits
    (plan_repo / "b.ts").write_text("export const B = 200;\n", encoding="utf-8")
    subprocess.run(["git", "add", "b.ts"], cwd=plan_repo, check=True, capture_output=True)
    subprocess.run(["git", "commit", "-m", "feat: edited b"], cwd=plan_repo, check=True, capture_output=True)
    assert atomic_commit.main(["--repo", str(plan_repo), "next", "--skip-worktree"]) == 2
    assert "modified staged content" in capsys.readouterr().err
    assert atomic_commit.main(["--repo", str(plan_repo), "next", "--skip-worktree", "--allow-staged-edits"]) == 0
    assert "Staged 3/3" in capsys.readouterr().out

    # 3. Manual commit on final Step 3 -> marks plan complete and deletes manifest
    subprocess.run(["git", "commit", "-m", "feat: add c manually"], cwd=plan_repo, check=True, capture_output=True)
    assert atomic_commit.main(["--repo", str(plan_repo), "next", "--skip-worktree"]) == 0
    assert "Commit plan complete." in capsys.readouterr().out
    assert not commit_plan.plan_file_path(plan_repo).exists()
