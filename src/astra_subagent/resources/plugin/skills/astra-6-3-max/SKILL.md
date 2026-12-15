---
name: astra-6-3-max
description: >-
  Delegates design, exploratory reasoning, mathematical derivations, and
  critical technical reviews to astra 6.3 max (or your configured Codex model)
  via the local codex CLI. Use when a task benefits from deep independent
  reasoning, rigorous math derivations, architecture design, or a second-opinion
  review without project-specific setup.
---

# Astra 6.3 Max Delegation (`astra-subagent`)

Delegate complex reasoning, architecture design, mathematical derivations, and technical reviews to `astra 6.3 max` (`service_tier="default"`, customizable via `~/.config/astra-subagent/config.json` or `ASTRA_*` env vars) through a dedicated, project-agnostic interface.

## Model & Execution Defaults

- **Model**: `gpt-6.3-astra` (`-m gpt-6.3-astra`, configurable via `ASTRA_MODEL` or `astra-subagent config set model ...`)
- **Reasoning effort**: `max` (`-c model_reasoning_effort="max"`)
- **Speed tier**: `default` (`-c service_tier="default"`, optional `"fast"` / `"priority"` override)
- **Timeout**: `null` (unlimited by default; pass `--timeout <seconds>` or `timeout_s` only when a cap is desired)
- **Isolation & reproducibility**: `--ephemeral`, `--ignore-user-config`, `--ignore-rules`, `--skip-git-repo-check`, `--color never`
- **Default sandbox**: `-s read-only` (configurable to `workspace-write` or `danger-full-access`)

## Primary Interface: Zero-Relay MCP (`astra-subagent`)

Use the `astra-subagent` MCP server tools directly:

- `astra_health()`: Verify local `codex` binary resolution, version, and authentication.
- `delegate_to_astra(prompt, mode="general", cwd=None, context_files=None, timeout_s=None, sandbox=None, dry_run=False, output_schema=None)`: Always pass `cwd` explicitly so the reasoning run sees the active workspace.

## Fallback Interface: CLI Wrapper (`delegate.sh`)

If MCP tools are unavailable, invoke [delegate.sh](./scripts/delegate.sh):

```bash
./scripts/delegate.sh doctor --json
./scripts/delegate.sh dry-run --mode math_derivation --json "Derive the Euler-Lagrange equation"
./scripts/delegate.sh run --mode design --cwd "$(pwd)" --context-file README.md --json "Design the component boundaries."
```

## Task Modes

| Mode | Purpose |
| --- | --- |
| `design` | Rigorous technical design: architecture, contracts, trade-offs, failure modes, and implementation plan. |
| `explore` | Deep exploratory reasoning: hypotheses, edge cases, unknowns/assumptions, and evidence-backed synthesis. |
| `math_derivation` | Complete step-by-step mathematical derivation with explicit assumptions, dimensional/boundary checks, and simplified final form. |
| `review` | Critical technical review: invariants, correctness, edge cases, failure handling, and prioritized security/reliability findings. |
| `general` | Thorough general analysis and directly actionable response. |
