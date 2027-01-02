#!/usr/bin/env python3
"""Concurrency-safe, worktree-isolated, strictly bounded store for verification reports.

Each report is written atomically (`tempfile.mkstemp` + `os.replace`) to a content-addressed
filename (`verify-<key>.json`) inside the active worktree's git dir (`git rev-parse --git-dir`),
so parallel agents never clobber one another or observe torn JSON reads.
"""

from __future__ import annotations

from enum import StrEnum
import hashlib
import json
import os
from pathlib import Path
import subprocess
import tempfile
from typing import Any

VERIFY_DIR_NAME = "crenet-verify"
VERIFY_FILE_PREFIX = "verify-"
VERIFY_FILE_SUFFIX = ".json"
TMP_FILE_PREFIX = ".tmp-verify-"
UNBORN_HEAD = "UNBORN"
EMPTY_STAGE_KEY = "empty"

MAX_VERIFY_REPORTS = 8
MAX_PERSISTED_STREAM_CHARS = 16_384
PERSISTED_HEAD_CHARS = 4_096
PERSISTED_TAIL_CHARS = 12_288
MAX_INLINE_FAILURE_CHARS = 4_096
MAX_INLINE_FAILURE_LINES = 40


class ReportKey(StrEnum):
    """JSON keys used inside persisted and compact verification reports."""

    COMMAND = "command"
    COMMAND_RESULTS = "command_results"
    COVERAGE = "coverage"
    DELTA_MISSED = "delta_missed"
    DELTA_PCT = "delta_pct"
    EFFECTIVE_LINES = "effective_lines"
    ERRORS = "errors"
    FAILED_COMMANDS = "failed_commands"
    LOGIC_LINES = "logic_lines"
    MISSED_LINES = "missed_lines"
    MODE = "mode"
    ONBOARDING = "onboarding"
    PASSED = "passed"
    PCT = "pct"
    PRODUCTION_FILES = "production_files"
    REGRESSED_FILES = "regressed_files"
    REPORT_PATH = "report_path"
    RETURNCODE = "returncode"
    SIZE_METRICS = "size_metrics"
    SNAPSHOT = "snapshot"
    STAGED_FILES = "staged_files"
    STATUS = "status"
    STDERR = "stderr"
    STDERR_TAIL = "stderr_tail"
    STDOUT = "stdout"
    STDOUT_TAIL = "stdout_tail"
    TEST_FILES = "test_files"
    VERIFY_KEY = "verify_key"
    VS_HEAD = "vs_head"
    WARNINGS = "warnings"


def _uid_tag() -> str:
    if hasattr(os, "getuid"):
        return str(os.getuid())
    return str(os.environ.get("USERNAME") or os.environ.get("USER") or "user")


def resolve_git_dir(repo: Path) -> Path:
    """Resolve the active git dir (supporting linked worktrees and submodule `gitdir:` files)."""
    res = subprocess.run(
        ["git", "rev-parse", "--git-dir"],
        cwd=str(repo),
        text=True,
        capture_output=True,
        check=False,
    )
    if res.returncode == 0 and res.stdout.strip():
        git_dir = Path(res.stdout.strip())
        return (git_dir if git_dir.is_absolute() else (repo / git_dir)).resolve()
    return (repo / ".git").resolve()


def compute_staged_verify_key(repo: Path, *, head_override: str | None = None) -> str:
    """Compute a read-only 12-hex SHA-256 fingerprint of `(HEAD, staged index entries)`."""
    if head_override is not None:
        head_token = head_override.strip().encode("utf-8")
    else:
        head_res = subprocess.run(
            ["git", "rev-parse", "--verify", "HEAD"],
            cwd=str(repo),
            capture_output=True,
            check=False,
        )
        head_token = (
            head_res.stdout.strip()
            if head_res.returncode == 0 and head_res.stdout.strip()
            else UNBORN_HEAD.encode("utf-8")
        )

    stage_res = subprocess.run(
        ["git", "ls-files", "--stage", "-z"],
        cwd=str(repo),
        capture_output=True,
        check=False,
    )
    hasher = hashlib.sha256()
    hasher.update(head_token)
    hasher.update(b"\x00")
    hasher.update(stage_res.stdout)
    return hasher.hexdigest()[:12]


def truncate_stream_head_tail(
    text: str,
    *,
    max_chars: int = MAX_PERSISTED_STREAM_CHARS,
    head_chars: int = PERSISTED_HEAD_CHARS,
    tail_chars: int = PERSISTED_TAIL_CHARS,
) -> str:
    """Cap a command output stream preserving head and tail context."""
    if len(text) <= max_chars:
        return text
    omitted = len(text) - head_chars - tail_chars
    if omitted <= 0:
        return text[:max_chars]
    return f"{text[:head_chars]}\n...[truncated {omitted} chars]...\n{text[-tail_chars:]}"


def truncate_failure_tail(
    text: str,
    *,
    max_lines: int = MAX_INLINE_FAILURE_LINES,
    max_chars: int = MAX_INLINE_FAILURE_CHARS,
) -> str:
    """Return the last `max_lines` lines capped to the last `max_chars` characters."""
    if not text:
        return ""
    lines = text.splitlines()
    tailed = "\n".join(lines[-max_lines:]) if len(lines) > max_lines else text
    if len(tailed) > max_chars:
        tailed = tailed[-max_chars:]
    return tailed


def atomic_write_json(target_path: Path, data: Any) -> None:
    """Atomically write UTF-8 JSON to `target_path` using same-dir temp file + `os.replace`."""
    target_path.parent.mkdir(parents=True, exist_ok=True)
    payload = json.dumps(data, indent=2)
    fd, tmp_name = tempfile.mkstemp(
        prefix=TMP_FILE_PREFIX,
        suffix=VERIFY_FILE_SUFFIX,
        dir=str(target_path.parent),
    )
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(payload)
            handle.flush()
        os.replace(tmp_name, target_path)
    except Exception:
        try:
            Path(tmp_name).unlink(missing_ok=True)
        except OSError:
            pass
        raise


def prune_verify_reports(target_dir: Path, *, max_reports: int = MAX_VERIFY_REPORTS) -> None:
    """Retain at most the newest `max_reports` completed `verify-*.json` files."""
    if max_reports < 1 or not target_dir.is_dir():
        return
    entries: list[tuple[int, str, Path]] = []
    try:
        for entry in target_dir.iterdir():
            name = entry.name
            if not (name.startswith(VERIFY_FILE_PREFIX) and name.endswith(VERIFY_FILE_SUFFIX)):
                continue
            try:
                st = entry.stat()
            except OSError:
                continue
            if entry.is_file():
                entries.append((st.st_mtime_ns, name, entry))
    except OSError:
        return

    entries.sort(key=lambda item: (item[0], item[1]), reverse=True)
    for _, _, victim in entries[max_reports:]:
        try:
            victim.unlink(missing_ok=True)
        except OSError:
            continue


def _bounded_command_results(results: list[dict[str, Any]]) -> list[dict[str, Any]]:
    bounded: list[dict[str, Any]] = []
    for item in results:
        bounded.append(
            {
                **item,
                ReportKey.STDOUT: truncate_stream_head_tail(str(item.get(ReportKey.STDOUT, ""))),
                ReportKey.STDERR: truncate_stream_head_tail(str(item.get(ReportKey.STDERR, ""))),
            }
        )
    return bounded


def persist_verify_report(
    repo: Path,
    report: dict[str, Any],
    *,
    verify_key: str | None = None,
    report_dir_override: Path | None = None,
) -> str | None:
    """Persist a bounded verification report atomically and attach `verify_key` + `report_path`."""
    key = verify_key or (
        EMPTY_STAGE_KEY if not report.get(ReportKey.STAGED_FILES) else compute_staged_verify_key(repo)
    )
    report[ReportKey.VERIFY_KEY] = key
    filename = f"{VERIFY_FILE_PREFIX}{key}{VERIFY_FILE_SUFFIX}"

    if report_dir_override is not None:
        candidates = [report_dir_override.resolve()]
    else:
        git_dir = resolve_git_dir(repo)
        git_dir_hash = hashlib.sha256(str(git_dir).encode("utf-8")).hexdigest()[:12]
        candidates = [
            git_dir / VERIFY_DIR_NAME,
            Path(tempfile.gettempdir()) / f"{VERIFY_DIR_NAME}-{_uid_tag()}-{git_dir_hash}",
        ]

    raw_results = report.get(ReportKey.COMMAND_RESULTS)
    persisted_payload = {
        **report,
        ReportKey.COMMAND_RESULTS: _bounded_command_results(raw_results) if isinstance(raw_results, list) else [],
    }

    for candidate_dir in candidates:
        target_path = candidate_dir / filename
        persisted_payload[ReportKey.REPORT_PATH] = str(target_path)
        try:
            atomic_write_json(target_path, persisted_payload)
            prune_verify_reports(candidate_dir)
            report[ReportKey.REPORT_PATH] = str(target_path)
            return str(target_path)
        except OSError:
            continue

    report[ReportKey.REPORT_PATH] = None
    return None


def format_compact_verify_response(report: dict[str, Any]) -> dict[str, Any]:
    """Return a low-token summary of a verification report while preserving key diagnostics."""
    sm = report.get(ReportKey.SIZE_METRICS) or {}
    compact_size = {
        ReportKey.EFFECTIVE_LINES: sm.get(ReportKey.EFFECTIVE_LINES, 0),
        ReportKey.LOGIC_LINES: sm.get(ReportKey.LOGIC_LINES, 0),
        ReportKey.PRODUCTION_FILES: sm.get(ReportKey.PRODUCTION_FILES, 0),
        ReportKey.TEST_FILES: sm.get(ReportKey.TEST_FILES, 0),
    }

    cov = report.get(ReportKey.COVERAGE) or {}
    compact_cov: dict[str, Any] = {
        ReportKey.STATUS: cov.get(ReportKey.STATUS),
        ReportKey.MODE: cov.get(ReportKey.MODE),
    }
    snap = cov.get(ReportKey.SNAPSHOT)
    if isinstance(snap, dict):
        compact_cov[ReportKey.PCT] = snap.get(ReportKey.PCT)
        compact_cov[ReportKey.MISSED_LINES] = snap.get(ReportKey.MISSED_LINES)
    vs_head = cov.get(ReportKey.VS_HEAD)
    if isinstance(vs_head, dict):
        compact_cov[ReportKey.DELTA_MISSED] = vs_head.get(ReportKey.DELTA_MISSED)
        compact_cov[ReportKey.DELTA_PCT] = vs_head.get(ReportKey.DELTA_PCT)
        if vs_head.get(ReportKey.REGRESSED_FILES):
            compact_cov[ReportKey.REGRESSED_FILES] = vs_head[ReportKey.REGRESSED_FILES]
    if cov.get(ReportKey.ONBOARDING) is not None:
        compact_cov[ReportKey.ONBOARDING] = cov[ReportKey.ONBOARDING]

    compact: dict[str, Any] = {
        ReportKey.PASSED: bool(report.get(ReportKey.PASSED)),
        ReportKey.STAGED_FILES: list(report.get(ReportKey.STAGED_FILES) or []),
        ReportKey.ERRORS: list(report.get(ReportKey.ERRORS) or []),
        ReportKey.WARNINGS: list(report.get(ReportKey.WARNINGS) or []),
        ReportKey.SIZE_METRICS: compact_size,
        ReportKey.COVERAGE: compact_cov,
        ReportKey.VERIFY_KEY: report.get(ReportKey.VERIFY_KEY),
        ReportKey.REPORT_PATH: report.get(ReportKey.REPORT_PATH),
    }

    if not compact[ReportKey.PASSED]:
        failed_cmds: list[dict[str, Any]] = []
        for item in report.get(ReportKey.COMMAND_RESULTS) or []:
            if isinstance(item, dict) and item.get(ReportKey.RETURNCODE, 0) != 0:
                failed_cmds.append(
                    {
                        ReportKey.COMMAND: item.get(ReportKey.COMMAND, ""),
                        ReportKey.RETURNCODE: item.get(ReportKey.RETURNCODE),
                        ReportKey.STDOUT_TAIL: truncate_failure_tail(str(item.get(ReportKey.STDOUT, ""))),
                        ReportKey.STDERR_TAIL: truncate_failure_tail(str(item.get(ReportKey.STDERR, ""))),
                    }
                )
        if failed_cmds:
            compact[ReportKey.FAILED_COMMANDS] = failed_cmds

    return compact
