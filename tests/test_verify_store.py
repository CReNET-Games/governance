"""Unit tests for scripts/verify_store.py."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path
import subprocess
import sys

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT / "scripts"))

import verify_store  # noqa: E402


@pytest.fixture
def git_repo(tmp_path: Path) -> Path:
    repo = tmp_path / "verify_store_repo"
    repo.mkdir()
    subprocess.run(["git", "init"], cwd=repo, check=True, capture_output=True)
    subprocess.run(["git", "config", "user.email", "dev@crenet.games"], cwd=repo, check=True)
    subprocess.run(["git", "config", "user.name", "Dev"], cwd=repo, check=True)
    subprocess.run(["git", "config", "commit.gpgsign", "false"], cwd=repo, check=True)
    (repo / "a.txt").write_text("hello\n", encoding="utf-8")
    subprocess.run(["git", "add", "a.txt"], cwd=repo, check=True, capture_output=True)
    subprocess.run(["git", "commit", "-m", "init"], cwd=repo, check=True, capture_output=True)
    return repo


def test_resolve_git_dir_standard_and_submodule_pointer(git_repo: Path, tmp_path: Path):
    assert verify_store.resolve_git_dir(git_repo) == (git_repo / ".git").resolve()

    actual_git_dir = tmp_path / "modules" / "sub"
    actual_git_dir.mkdir(parents=True)
    subprocess.run(["git", "init", "--bare"], cwd=actual_git_dir, check=True, capture_output=True)
    sub_repo = tmp_path / "sub_repo"
    sub_repo.mkdir()
    (sub_repo / ".git").write_text(f"gitdir: {actual_git_dir}\n", encoding="utf-8")
    assert verify_store.resolve_git_dir(sub_repo) == actual_git_dir.resolve()


def test_compute_staged_verify_key_changes_with_stage_and_head(git_repo: Path):
    k1 = verify_store.compute_staged_verify_key(git_repo)
    assert len(k1) == 12

    (git_repo / "b.txt").write_text("world\n", encoding="utf-8")
    subprocess.run(["git", "add", "b.txt"], cwd=git_repo, check=True, capture_output=True)
    k2 = verify_store.compute_staged_verify_key(git_repo)
    assert k2 != k1

    subprocess.run(["git", "commit", "-m", "add b"], cwd=git_repo, check=True, capture_output=True)
    k3 = verify_store.compute_staged_verify_key(git_repo)
    assert k3 != k2


def test_truncate_helpers():
    short = "ok\n"
    assert verify_store.truncate_stream_head_tail(short, max_chars=20) == short

    long_text = "H" * 10 + "M" * 50 + "T" * 10
    capped = verify_store.truncate_stream_head_tail(long_text, max_chars=30, head_chars=10, tail_chars=10)
    assert capped.startswith("H" * 10)
    assert capped.endswith("T" * 10)
    assert "truncated 50 chars" in capped

    many_lines = "\n".join(f"line-{i}" for i in range(60))
    tailed = verify_store.truncate_failure_tail(many_lines, max_lines=5, max_chars=200)
    assert tailed.splitlines() == [f"line-{i}" for i in range(55, 60)]


def test_persist_verify_report_lru_bound_and_concurrency(git_repo: Path, tmp_path: Path):
    out_dir = tmp_path / "reports"
    for i in range(11):
        rep = {
            "passed": True,
            "staged_files": [f"f{i}.py"],
            "errors": [],
            "warnings": [],
            "size_metrics": {},
            "coverage": {},
            "command_results": [{"command": "pytest", "returncode": 0, "stdout": "x" * 20_000, "stderr": ""}],
        }
        path_str = verify_store.persist_verify_report(
            git_repo, rep, verify_key=f"seq{i:09d}", report_dir_override=out_dir
        )
        assert path_str is not None and Path(path_str).is_file()

    kept = sorted(p.name for p in out_dir.glob("verify-*.json"))
    assert len(kept) == verify_store.MAX_VERIFY_REPORTS

    sample_payload = json.loads((out_dir / kept[-1]).read_text(encoding="utf-8"))
    assert "truncated" in sample_payload["command_results"][0]["stdout"]

    # Concurrent writers must never leave torn JSON or exceed MAX_VERIFY_REPORTS
    conc_dir = tmp_path / "concurrent"

    def _write_one(idx: int) -> str | None:
        return verify_store.persist_verify_report(
            git_repo,
            {
                "passed": idx % 2 == 0,
                "staged_files": [f"c{idx}.py"],
                "errors": [],
                "warnings": [],
                "size_metrics": {},
                "coverage": {},
                "command_results": [{"command": "test", "returncode": 0, "stdout": f"ok {idx}", "stderr": ""}],
            },
            verify_key=f"conc{idx:08d}",
            report_dir_override=conc_dir,
        )

    with ThreadPoolExecutor(max_workers=6) as pool:
        results = list(pool.map(_write_one, range(18)))
    assert all(r is not None for r in results)

    conc_files = list(conc_dir.glob("verify-*.json"))
    assert len(conc_files) <= verify_store.MAX_VERIFY_REPORTS
    for f in conc_files:
        parsed = json.loads(f.read_text(encoding="utf-8"))
        assert isinstance(parsed, dict)


def test_format_compact_verify_response_pass_and_fail():
    base = {
        "passed": True,
        "staged_files": ["a.py"],
        "errors": [],
        "warnings": ["minor"],
        "size_metrics": {
            "effective_lines": 10,
            "logic_lines": 10,
            "production_files": 1,
            "test_files": 0,
            "blank_lines": 99,
        },
        "coverage": {
            "status": "evaluated",
            "mode": "error",
            "snapshot": {"pct": 90.0, "missed_lines": 2},
            "vs_head": {"delta_missed": 0, "delta_pct": 1.5, "regressed_files": []},
            "onboarding": None,
        },
        "command_results": [{"command": "pytest", "returncode": 0, "stdout": "huge output", "stderr": ""}],
        "verify_key": "abc123def456",
        "report_path": "/tmp/verify-abc123def456.json",
    }
    compact_pass = verify_store.format_compact_verify_response(base)
    assert "command_results" not in compact_pass
    assert "failed_commands" not in compact_pass
    assert compact_pass["size_metrics"] == {
        "effective_lines": 10,
        "logic_lines": 10,
        "production_files": 1,
        "test_files": 0,
    }
    assert compact_pass["coverage"]["pct"] == 90.0
    assert compact_pass["report_path"] == "/tmp/verify-abc123def456.json"

    failing = {
        **base,
        "passed": False,
        "errors": ["pytest failed"],
        "command_results": [{"command": "pytest", "returncode": 1, "stdout": "FAIL test_x", "stderr": "boom"}],
    }
    compact_fail = verify_store.format_compact_verify_response(failing)
    assert compact_fail["failed_commands"][0]["returncode"] == 1
    assert "FAIL test_x" in compact_fail["failed_commands"][0]["stdout_tail"]
    assert "boom" in compact_fail["failed_commands"][0]["stderr_tail"]
