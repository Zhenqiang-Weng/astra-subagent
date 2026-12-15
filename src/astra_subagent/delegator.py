"""Structured subagent delegation layer on top of CodexRunner."""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, Field, field_validator

from astra_subagent.codex_runner import CodexRunner
from astra_subagent.config import AstraConfig, SandboxMode, config_from_env

TaskMode = Literal["design", "explore", "math_derivation", "review", "general"]

TASK_MODE_INSTRUCTIONS: dict[TaskMode, str] = {
    "design": (
        "Provide a rigorous technical design. Cover architecture, component boundaries, "
        "interfaces/contracts, trade-offs, failure modes, and a concrete implementation plan."
    ),
    "explore": (
        "Perform deep exploratory reasoning. Generate hypotheses, analyze edge cases, "
        "identify unknowns or assumptions, and synthesize evidence-backed findings."
    ),
    "math_derivation": (
        "Perform a complete, step-by-step mathematical derivation. State all assumptions, "
        "definitions, and constraints explicitly, verify boundary/dimensional consistency, "
        "and present the final simplified expression clearly."
    ),
    "review": (
        "Perform a critical technical review. Audit correctness, invariants, edge cases, "
        "failure handling, and security/reliability risks, prioritizing actionable findings."
    ),
    "general": (
        "Analyze the task thoroughly and provide a clear, accurate, directly actionable response."
    ),
}

DEFAULT_MAX_FILE_CHARS = 32_000
DEFAULT_MAX_TOTAL_CHARS = 120_000


class DelegationRequest(BaseModel):
    """Input request for delegating a task to astra 6.3 max."""

    mode: TaskMode = "general"
    prompt: str
    context_files: list[str] = Field(default_factory=list)
    cwd: str | None = None
    timeout_s: float | None = Field(default=None, gt=0.0, allow_inf_nan=False)
    sandbox: SandboxMode = "read-only"
    output_schema: dict[str, Any] | None = None
    dry_run: bool = False

    @field_validator("cwd")
    @classmethod
    def _validate_cwd(cls, value: str | None) -> str | None:
        if value is not None and not value.strip():
            raise ValueError("cwd must not be empty.")
        return value


class DelegationResult(BaseModel):
    """Structured output returned from delegating a task to astra 6.3 max."""

    ok: bool
    mode: TaskMode
    answer: str = ""
    model: str
    reasoning_effort: str
    speed_tier: str
    effective_service_tier: str | None = None
    cwd: str
    thread_id: str | None = None
    exit_code: int | None = None
    timed_out: bool = False
    duration_s: float = 0.0
    usage: dict[str, int] = Field(default_factory=dict)
    warnings: list[str] = Field(default_factory=list)
    error: str | None = None
    command: list[str] = Field(default_factory=list)
    dry_run: bool = False
    rendered_prompt: str = ""

    def to_markdown(self) -> str:
        """Render a concise human-readable Markdown report."""
        if self.dry_run:
            status = "DRY RUN"
        elif self.ok:
            status = "SUCCESS"
        elif self.timed_out:
            status = "TIMED OUT"
        else:
            status = "FAILED"

        tier_display = (
            f"{self.speed_tier} -> {self.effective_service_tier}"
            if self.effective_service_tier
            else self.speed_tier
        )
        lines: list[str] = [
            f"## Astra Delegation Result ({status})",
            f"- **Mode**: `{self.mode}`",
            f"- **Model**: `{self.model}` "
            f"(reasoning: `{self.reasoning_effort}`, speed: `{tier_display}`)",
            f"- **Working Directory**: `{self.cwd}`",
            f"- **Duration**: `{self.duration_s:.3f}s`",
        ]
        if self.thread_id:
            lines.append(f"- **Thread ID**: `{self.thread_id}`")
        if self.exit_code is not None:
            lines.append(f"- **Exit Code**: `{self.exit_code}`")
        if self.usage:
            usage_summary = ", ".join(f"{k}={v}" for k, v in sorted(self.usage.items()))
            lines.append(f"- **Usage**: {usage_summary}")
        if self.warnings:
            lines.append("")
            lines.append("### Warnings")
            for warning in self.warnings:
                lines.append(f"- {warning}")
        if self.error:
            lines.append("")
            lines.append("### Error")
            lines.append(self.error)
        if self.dry_run and self.command:
            lines.append("")
            lines.append("### Command Trace")
            lines.append("```json")
            import json

            lines.append(json.dumps(self.command, indent=2))
            lines.append("```")
        if self.answer:
            lines.append("")
            lines.append("### Response")
            lines.append(self.answer)
        return "\n".join(lines)


def load_context_files(
    context_files: list[str],
    cwd: str,
    max_file_chars: int = DEFAULT_MAX_FILE_CHARS,
    max_total_chars: int = DEFAULT_MAX_TOTAL_CHARS,
) -> tuple[list[tuple[str, str]], list[str]]:
    """Load context files safely without crashing on missing, directory, or binary inputs."""
    entries: list[tuple[str, str]] = []
    warnings: list[str] = []
    total_chars = 0
    base_dir = Path(cwd)

    for raw_path in context_files:
        cleaned = raw_path.strip()
        if not cleaned:
            warnings.append("Ignored empty context file path.")
            entries.append(("<empty>", "[Unavailable context file: <empty> (empty path)]"))
            continue

        candidate = Path(cleaned).expanduser()
        resolved = candidate if candidate.is_absolute() else base_dir / candidate

        try:
            if not resolved.exists():
                warnings.append(f"Context file not found: {raw_path}")
                entries.append((raw_path, f"[Unavailable context file: {raw_path} (not found)]"))
                continue

            if not resolved.is_file():
                warnings.append(f"Context path is not a regular file: {raw_path}")
                entries.append(
                    (raw_path, f"[Unavailable context file: {raw_path} (not a regular file)]")
                )
                continue

            raw_bytes = resolved.read_bytes()
        except OSError as exc:
            warnings.append(f"Failed to read context file {raw_path}: {exc}")
            entries.append(
                (raw_path, f"[Unavailable context file: {raw_path} (unreadable: {exc})]")
            )
            continue

        if b"\x00" in raw_bytes:
            warnings.append(f"Context file appears to be binary: {raw_path}")
            entries.append(
                (raw_path, f"[Unavailable context file: {raw_path} (binary file omitted)]")
            )
            continue

        try:
            text = raw_bytes.decode("utf-8")
        except UnicodeDecodeError:
            warnings.append(f"Context file is not valid UTF-8: {raw_path}")
            entries.append(
                (
                    raw_path,
                    f"[Unavailable context file: {raw_path} (binary or non-UTF-8 file omitted)]",
                )
            )
            continue

        remaining = max_total_chars - total_chars
        if remaining <= 0:
            warnings.append(
                f"Context file omitted because total context limit ({max_total_chars} chars) "
                f"was reached: {raw_path}"
            )
            entries.append(
                (
                    raw_path,
                    f"[Omitted context file: {raw_path} "
                    f"(total context limit {max_total_chars} chars reached)]",
                )
            )
            continue

        budget = min(max_file_chars, remaining)
        if len(text) > budget:
            if remaining < max_file_chars:
                text = (
                    text[:remaining]
                    + f"\n... [truncated at total context limit of {max_total_chars} chars]"
                )
                total_chars += remaining
                warnings.append(
                    f"Context file truncated to fit total context limit ({max_total_chars} chars): "
                    f"{raw_path}"
                )
            else:
                text = (
                    text[:max_file_chars]
                    + f"\n... [truncated after {max_file_chars} chars]"
                )
                total_chars += len(text)
                warnings.append(f"Context file truncated to {max_file_chars} chars: {raw_path}")
        else:
            total_chars += len(text)

        entries.append((raw_path, text))

    return entries, warnings


def build_prompt(
    request: DelegationRequest,
    cwd: str | None = None,
    *,
    context_entries: list[tuple[str, str]] | None = None,
) -> str:
    """Build the structured delegation prompt envelope sent via stdin to `codex exec`."""
    if cwd is not None:
        if not cwd.strip():
            raise ValueError("cwd must not be empty.")
        resolved_cwd = cwd
    elif request.cwd is not None:
        if not request.cwd.strip():
            raise ValueError("cwd must not be empty.")
        resolved_cwd = request.cwd
    else:
        resolved_cwd = os.getcwd()
    if context_entries is None:
        context_entries, _ = load_context_files(request.context_files, resolved_cwd)

    sections: list[str] = [
        f"[Task Mode]\n{request.mode}",
        f"[Instructions]\n{TASK_MODE_INSTRUCTIONS[request.mode]}",
        f"[Working Directory]\n{resolved_cwd}",
    ]

    if context_entries:
        ctx_blocks = [
            f"--- BEGIN FILE: {path} ---\n{content}\n--- END FILE: {path} ---"
            for path, content in context_entries
        ]
        sections.append("[Context Files]\n" + "\n\n".join(ctx_blocks))

    sections.append(f"[Task Prompt]\n{request.prompt.strip()}")
    return "\n\n".join(sections)


def delegate_task(
    request: DelegationRequest,
    *,
    config: AstraConfig | None = None,
    runner: CodexRunner | None = None,
) -> DelegationResult:
    """Delegate a task to `astra 6.3 max` and return a structured result."""
    if not request.prompt or not request.prompt.strip():
        raise ValueError("Prompt must not be empty.")

    effective_config = config or (runner.config if runner is not None else config_from_env())
    active_runner = runner or CodexRunner(effective_config)
    effective_timeout = (
        request.timeout_s
        if "timeout_s" in request.model_fields_set
        else effective_config.timeout_s
    )
    effective_sandbox = (
        request.sandbox
        if "sandbox" in request.model_fields_set
        else effective_config.sandbox
    )

    resolved_cwd = (
        os.path.abspath(os.path.expanduser(request.cwd))
        if request.cwd is not None
        else os.getcwd()
    )

    context_entries, context_warnings = load_context_files(request.context_files, resolved_cwd)
    rendered_prompt = build_prompt(request, resolved_cwd, context_entries=context_entries)

    try:
        run_res = active_runner.run(
            rendered_prompt,
            cwd=resolved_cwd,
            timeout_s=effective_timeout,
            sandbox=effective_sandbox,
            output_schema=request.output_schema,
            dry_run=request.dry_run,
        )
    except (FileNotFoundError, OSError) as exc:
        return DelegationResult(
            ok=False,
            mode=request.mode,
            answer="",
            model=effective_config.model,
            reasoning_effort=effective_config.reasoning_effort,
            speed_tier=effective_config.speed_tier,
            effective_service_tier=None,
            cwd=resolved_cwd,
            warnings=context_warnings,
            error=str(exc),
            dry_run=request.dry_run,
            rendered_prompt=rendered_prompt,
        )

    combined_warnings = list(dict.fromkeys([*context_warnings, *run_res.warnings]))
    return DelegationResult(
        ok=run_res.ok,
        mode=request.mode,
        answer=run_res.answer,
        model=run_res.model,
        reasoning_effort=run_res.reasoning_effort,
        speed_tier=run_res.speed_tier,
        effective_service_tier=run_res.effective_service_tier,
        cwd=resolved_cwd,
        thread_id=run_res.thread_id,
        exit_code=run_res.exit_code,
        timed_out=run_res.timed_out,
        duration_s=run_res.duration_s,
        usage=run_res.usage,
        warnings=combined_warnings,
        error=run_res.error,
        command=run_res.command,
        dry_run=run_res.dry_run,
        rendered_prompt=rendered_prompt,
    )
