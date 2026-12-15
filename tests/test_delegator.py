"""Tests for astra_subagent.delegator."""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from astra_subagent.delegator import (
    TASK_MODE_INSTRUCTIONS,
    DelegationRequest,
    TaskMode,
    build_prompt,
    delegate_task,
    load_context_files,
)


@pytest.mark.parametrize(
    "mode",
    ["design", "explore", "math_derivation", "review", "general"],
)
def test_build_prompt_includes_mode_instructions_and_cwd(
    tmp_path: Path,
    mode: TaskMode,
) -> None:
    req = DelegationRequest(mode=mode, prompt="Analyze invariance", cwd=str(tmp_path))
    rendered = build_prompt(req, str(tmp_path))
    assert f"[Task Mode]\n{mode}" in rendered
    assert TASK_MODE_INSTRUCTIONS[mode] in rendered
    assert f"[Working Directory]\n{tmp_path}" in rendered
    assert "[Task Prompt]\nAnalyze invariance" in rendered


def test_load_context_files_relative_truncation_missing_dir_and_binary(tmp_path: Path) -> None:
    good_file = tmp_path / "notes.txt"
    good_file.write_text("alpha " * 30, encoding="utf-8")

    subdir = tmp_path / "subdir"
    subdir.mkdir()

    binary_file = tmp_path / "blob.bin"
    binary_file.write_bytes(b"\x00\x01\x02\xff\xfe")

    entries, warnings = load_context_files(
        ["notes.txt", "missing.txt", "subdir", "blob.bin"],
        str(tmp_path),
        max_file_chars=25,
        max_total_chars=100,
    )

    assert len(entries) == 4
    assert entries[0][0] == "notes.txt"
    assert "truncated after 25 chars" in entries[0][1]
    assert "not found" in entries[1][1]
    assert "not a regular file" in entries[2][1]
    assert "binary file omitted" in entries[3][1]
    assert len(warnings) == 4


def test_delegate_task_defaults_cwd_to_os_getcwd(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    fake_codex: Path,
) -> None:
    monkeypatch.chdir(tmp_path)
    req = DelegationRequest(mode="math_derivation", prompt="Derive F=ma", dry_run=True)
    res = delegate_task(req)
    assert res.ok is True
    assert res.dry_run is True
    assert res.cwd == os.path.abspath(str(tmp_path))
    assert "Command Trace" in res.to_markdown()


def test_delegate_task_live_fake_codex_and_missing_binary_graceful(
    tmp_path: Path,
    fake_codex: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    ctx = tmp_path / "context.md"
    ctx.write_text("Equation: L = T - V", encoding="utf-8")

    req = DelegationRequest(
        mode="math_derivation",
        prompt="Derive Euler-Lagrange",
        context_files=["context.md"],
        cwd=str(tmp_path),
    )
    res = delegate_task(req)
    assert res.ok is True
    assert res.answer == "DERIVED_OK"
    assert "--- BEGIN FILE: context.md ---" in res.rendered_prompt
    assert "Equation: L = T - V" in res.rendered_prompt
    md = res.to_markdown()
    assert "## Astra Delegation Result (SUCCESS)" in md
    assert "DERIVED_OK" in md

    # Invalid explicit ASTRA_CODEX_BIN returns structured ok=False result
    monkeypatch.setenv("ASTRA_CODEX_BIN", str(tmp_path / "missing-codex"))
    err_res = delegate_task(req)
    assert err_res.ok is False
    assert err_res.error is not None
