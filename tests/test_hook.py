"""Unit and integration tests for the unified scripts/hook.py dispatcher."""

from __future__ import annotations

import io
import json
import os
from pathlib import Path
import subprocess
import sys

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT / "scripts"))

import harness  # noqa: E402
import hook  # noqa: E402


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


@pytest.mark.parametrize(
    ("payload", "env", "expected_harness", "expected_event"),
    [
        (
            {"hookEventName": "PostToolUse", "workspacePaths": ["/tmp"], "toolCall": {"name": "create_file"}},
            {},
            "antigravity",
            "post_tool_use",
        ),
        (
            {"hookEventName": "PostInvocation", "conversationId": "c1"},
            {},
            "antigravity",
            "post_invocation",
        ),
        (
            {"hookEventName": "Stop", "terminationReason": "NO_TOOL_CALL"},
            {},
            "antigravity",
            "stop",
        ),
        (
            {"hook_event_name": "PostToolUse", "tool_name": "Write", "tool_input": {}},
            {},
            "claude",
            "post_tool_use",
        ),
        (
            {"session_id": "s1", "transcript_path": "/tmp/t.jsonl", "cwd": "/tmp"},
            {},
            "claude",
            "stop",
        ),
        (
            {"hook_event_name": "Stop", "stop_hook_active": False},
            {"CLAUDE_PROJECT_DIR": "/tmp"},
            "claude",
            "stop",
        ),
        (
            {"workspace_roots": ["/tmp"], "tool_name": "mcp_img"},
            {},
            "cursor",
            "post_tool_use",
        ),
    ],
)
def test_detect_harness_and_event(
    payload: dict,
    env: dict[str, str],
    expected_harness: str,
    expected_event: str,
):
    assert harness.detect_harness(payload, env=env) == expected_harness
    assert harness.detect_event(payload) == expected_event


def test_antigravity_lifecycle_create_file_delete_clear_and_stop_continue(git_repo: Path):
    bad_ts = git_repo / "src" / "bad.ts"
    bad_ts.parent.mkdir(parents=True)
    bad_ts.write_text("export type Role = 'a' | 'b';\n", encoding="utf-8")

    base = {"conversationId": "conv-hook-agy", "workspacePaths": [str(git_repo)]}
    marker = hook._marker_path(base)
    marker.unlink(missing_ok=True)

    # create_file with AbsolutePath records violation in unified marker
    post_res = hook.dispatch(
        {**base, "hookEventName": "PostToolUse", "toolCall": {"name": "create_file", "args": {"AbsolutePath": str(bad_ts)}}},
        repo_root=git_repo,
    )
    assert post_res == {}
    assert marker.exists()

    # Deleting the file clears its stale marker entry
    bad_ts.unlink()
    hook.dispatch(
        {**base, "hookEventName": "PostToolUse", "toolCall": {"name": "edit_file", "args": {"Path": str(bad_ts)}}},
        repo_root=git_repo,
    )
    assert not marker.exists()

    # Recreate, verify PostInvocation injects and Stop returns decision="continue"
    bad_ts.write_text("export type Role = 'a' | 'b';\n", encoding="utf-8")
    hook.dispatch(
        {**base, "hookEventName": "PostToolUse", "toolCall": {"name": "create_file", "args": {"AbsolutePath": str(bad_ts)}}},
        repo_root=git_repo,
    )
    inv_res = hook.dispatch({**base, "hookEventName": "PostInvocation"}, repo_root=git_repo)
    assert not marker.exists()
    assert "no-string-literal-union" in inv_res["injectSteps"][0]["systemMessage"]["systemMessage"]

    stop_res = hook.dispatch({**base, "hookEventName": "Stop", "terminationReason": "NO_TOOL_CALL"}, repo_root=git_repo)
    assert stop_res["decision"] == "continue"
    assert "no-string-literal-union" in stop_res["reason"]

    # Loop guards allow stop
    assert (
        hook.dispatch(
            {**base, "hookEventName": "Stop", "terminationReason": "NO_TOOL_CALL", "continuationActive": True},
            repo_root=git_repo,
        )["decision"]
        == "allow"
    )
    assert (
        hook.dispatch(
            {**base, "hookEventName": "Stop", "terminationReason": "MAX_INVOCATIONS"},
            repo_root=git_repo,
        )["decision"]
        == "allow"
    )


def test_generate_image_prompt_captured_and_preserved_on_cursor_stop(git_repo: Path):
    (git_repo / "sprite.png").write_bytes(b"png")
    base = {"conversation_id": "conv-cursor-img", "workspace_roots": [str(git_repo)]}
    marker = hook._marker_path(base)
    marker.unlink(missing_ok=True)

    hook.dispatch(
        {**base, "tool_name": "generate_image", "tool_input": {"Prompt": "Isometric mech hangar"}},
        repo_root=git_repo,
    )
    assert marker.exists()

    stop_res = hook.dispatch({**base, "hook_event_name": "stop"}, repo_root=git_repo)
    assert stop_res["decision"] == "block"
    assert "Isometric mech hangar" in stop_res["followup_message"]


def test_claude_lifecycle_blocks_code_and_asset_violations(git_repo: Path):
    bad_ts = git_repo / "src" / "c.ts"
    bad_ts.parent.mkdir(parents=True)
    bad_ts.write_text("export type Mode = 'x' | 'y';\n", encoding="utf-8")

    res_code = hook.dispatch(
        {"hook_event_name": "PostToolUse", "tool_name": "Write", "tool_input": {"file_path": str(bad_ts)}},
        repo_root=git_repo,
    )
    assert res_code["decision"] == "block"
    assert "no-string-literal-union" in res_code["reason"]

    (git_repo / "hero.png").write_bytes(b"png")
    res_asset = hook.dispatch(
        {"hook_event_name": "PostToolUse", "tool_name": "Bash", "tool_input": {"command": "python3 gen.py"}},
        repo_root=git_repo,
    )
    assert res_asset["decision"] == "block"
    assert "hero.png" in res_asset["reason"]

    assert hook.dispatch({"hook_event_name": "Stop", "stop_hook_active": False}, repo_root=git_repo)["decision"] == "block"
    assert hook.dispatch({"hook_event_name": "Stop", "stop_hook_active": True}, repo_root=git_repo) == {}


def test_symlink_entrypoints_execute_from_root_and_subdir():
    agy_payload = json.dumps({"hookEventName": "PostInvocation", "conversationId": "symlink-smoke-agy"})
    res_agy = subprocess.run(
        ["python3", "./hook.py"],
        cwd=REPO_ROOT / ".agents",
        input=agy_payload,
        text=True,
        capture_output=True,
        check=True,
    )
    assert json.loads(res_agy.stdout) == {}

    claude_payload = json.dumps({"hook_event_name": "Stop", "stop_hook_active": True})
    env = {**os.environ, "CLAUDE_PROJECT_DIR": str(REPO_ROOT)}
    res_claude = subprocess.run(
        ["python3", f"{REPO_ROOT}/.claude/hooks/hook.py"],
        cwd=REPO_ROOT / "scripts",
        env=env,
        input=claude_payload,
        text=True,
        capture_output=True,
        check=True,
    )
    assert json.loads(res_claude.stdout) == {}


def test_main_in_process_and_unknown_event(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
):
    assert hook.dispatch({}, harness="claude", event="unknown") == {}
    assert hook.dispatch({}, harness="antigravity", event="unknown") == {"decision": "allow"}

    monkeypatch.setattr(sys, "stdin", io.StringIO("{}"))
    rc = hook.main(["--harness", "antigravity", "--event", "post_invocation"])
    assert rc == 0
    assert json.loads(capsys.readouterr().out) == {}


def test_corrupt_asset_ledger_in_post_tool_use_and_stop(git_repo: Path):
    ledger_path = git_repo / "docs" / "assets_ledger.json"
    ledger_path.parent.mkdir(parents=True, exist_ok=True)
    ledger_path.write_text("{bad", encoding="utf-8")

    base1 = {"hookEventName": "PostToolUse", "conversationId": "corrupt-1"}
    hook.dispatch({**base1, "toolCall": {"name": "generate_image", "args": {}}}, repo_root=git_repo)
    inv_res = hook.dispatch(
        {"hookEventName": "PostInvocation", "conversationId": "corrupt-1"}, repo_root=git_repo
    )
    assert "[ASSET PROVENANCE ERROR]" in inv_res["injectSteps"][0]["systemMessage"]["systemMessage"]

    stop_res = hook.dispatch(
        {"hookEventName": "Stop", "conversationId": "corrupt-2", "terminationReason": "NO_TOOL_CALL"},
        repo_root=git_repo,
    )
    assert stop_res["decision"] == "continue"
    assert "[ASSET PROVENANCE ERROR]" in stop_res["reason"]

    # Fixing the ledger and running an asset-checked tool clears stale marker state
    ledger_path.write_text('{"version": 2, "assets": {}}', encoding="utf-8")
    hook.dispatch({**base1, "toolCall": {"name": "generate_image", "args": {}}}, repo_root=git_repo)
    assert not hook._marker_path(base1).exists()


def test_dirty_worktree_diff_scoped_and_post_invocation_deleted_file(git_repo: Path):
    tracked = git_repo / "src" / "tracked.ts"
    tracked.parent.mkdir(parents=True, exist_ok=True)
    tracked.write_text("export type Old = 'a' | 'b';\nexport const x = 1;\n", encoding="utf-8")
    subprocess.run(["git", "add", "src/tracked.ts"], cwd=git_repo, check=True, capture_output=True)
    subprocess.run(["git", "commit", "-m", "add tracked"], cwd=git_repo, check=True, capture_output=True)

    # Touching an unrelated line passes because validate_dirty_worktree is diff-scoped
    tracked.write_text("export type Old = 'a' | 'b';\nexport const x = 2;\n", encoding="utf-8")
    assert hook.validate_dirty_worktree(git_repo) == []

    # PostInvocation skips marker entries whose files no longer exist on disk
    payload = {"conversationId": "deleted-marker"}
    marker = hook._marker_path(payload)
    harness.save_marker(
        marker,
        {
            harness.MARKER_CODE_VIOLATIONS_KEY: {
                "src/gone.ts": [
                    {"path": "src/gone.ts", "line": 1, "rule_id": "no-string-literal-union", "message": "x"}
                ]
            }
        },
    )
    assert hook.handle_post_invocation(payload, repo_root=git_repo) == {}
    assert not marker.exists()
