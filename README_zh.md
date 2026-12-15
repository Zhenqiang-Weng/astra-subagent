<!-- mcp-name: io.github.Zhenqiang-Weng/astra-subagent -->

# astra-subagent

[English](README.md) | [中文](README_zh.md)

[![CI](https://github.com/Zhenqiang-Weng/astra-subagent/actions/workflows/ci.yml/badge.svg)](https://github.com/Zhenqiang-Weng/astra-subagent/actions/workflows/ci.yml) [![astra-subagent MCP server](https://glama.ai/mcp/servers/Zhenqiang-Weng/astra-subagent/badges/score.svg)](https://glama.ai/mcp/servers/Zhenqiang-Weng/astra-subagent)

[![Indexed on TensorBlock MCP Index](https://mcp-index.tensorblock.co/v1/servers/github-zhenqiang-weng-astra-subagent-a317969b/badge.svg)](https://www.tensorblock.co/mcp/servers/github-zhenqiang-weng-astra-subagent-a317969b)

![astra-subagent](docs/social-preview.png)

**通过 CLI、stdio MCP 或一键 Antigravity 插件，让任意 AI 编程 Agent 直接将深度推理、架构设计、数学推导与代码审查委派给 `gpt-6.3-astra`（`reasoning_effort="max"`、`service_tier="default"`）或任意 Codex 模型。**

零手动复制粘贴中转、零项目硬编码、默认不设任务超时上限（按需可选超时）。开箱支持 **Antigravity**、**Codex CLI**、**Claude Code**、**Cursor** 和 **OpenCode**。

## 60 秒快速上手

环境要求：**Python `>= 3.11`**（macOS / Linux）与已登录的本地 `codex` CLI（`codex login`）。

### 1. 安装

```bash
uv tool install git+https://github.com/Zhenqiang-Weng/astra-subagent.git
```

### 2. 检查 `codex` 与参数兼容性（零 Token 消耗）

```bash
astra-subagent doctor --check-flags
astra-subagent dry-run --mode math_derivation "Derive the Euler-Lagrange equation"
```

### 3. 接入你的 AI 客户端

- **Antigravity（推荐：一键安装 Subagent + Skill + MCP）：**

  ```bash
  astra-subagent plugin install
  astra-subagent plugin status
  ```

  *（使用插件模式时**无需**再运行 `install-mcp --client antigravity`，避免工具重复注册；如检测到冲突，`plugin install` 会自动提示清理命令。）*

- **其他 MCP 客户端（Codex CLI、Claude Code、Cursor、OpenCode）：**

  ```bash
  astra-subagent install-mcp --client codex     # ~/.codex/config.toml（自动配置 tool_timeout_sec = 3600）
  astra-subagent install-mcp --client claude    # ~/.claude.json
  astra-subagent install-mcp --client cursor    # ~/.cursor/mcp.json
  astra-subagent install-mcp --client opencode  # ~/.config/opencode/opencode.json
  ```

  可先加 `--dry-run` 预览修改，或用 `astra-subagent mcp-config --client <client>` 手动打印配置片段。卸载请运行 `astra-subagent uninstall-mcp --client <client>` 或 `astra-subagent plugin uninstall`。

### 4. 在 Agent 中直接使用

> *「请把 `src/core.py` 的架构与边界故障审查委派给 `astra 6.3 max`（使用 `mode='review'`）。」*

## 核心特性

- **经过严格验证的 `codex exec` 调用**：
  - 默认模型：`-m gpt-6.3-astra`（可自定义任意 Codex 模型）
  - 默认推理强度：`-c model_reasoning_effort="max"`
  - 默认服务档位：`-c service_tier="default"`（支持按需切换 `"fast"` / `"priority"`）
  - 干净隔离默认参数：`--ephemeral`、`--ignore-user-config`、`--ignore-rules`、`--skip-git-repo-check`、`-s read-only`、`--color never`
  - 全量经由 `stdin`（`-`）传入 Prompt，以 `-` 开头、含引号或多行公式/代码的提示词绝不会被误判为 CLI 参数
  - 双路输出捕获（`--json` JSONL 事件流 + `-o <last_message_file>`），稳定解析 `reasoning_output_tokens`、退出码为 `0` 时的警告、服务档位回退、`turn.failed` 报错以及可选超时时的进程组清理（`SIGTERM` -> `SIGKILL` + 局部输出回收）
- **默认不设任务超时上限**：
  - `timeout_s` 默认为 `null`（不限时），深度多分钟推理不会被中途强杀；仅在显式传入 `--timeout` / `timeout_s` 或配置项时生效，且可用 `--no-timeout` 临时解除环境变量/配置中的超时限制。
- **Wheel 内置 Antigravity 插件**：
  - 插件资产直接随 Python 包分发（`astra-subagent plugin install|status|uninstall`），修复了 `agents/astra-6-3-max.md` 的静态工具列表（仅声明内置工具 + `inheritMcp: true`），并自动固定 GUI 环境可执行路径。
- **结构化委派引擎**：
  - 内置 5 种模式（`design`、`explore`、`math_derivation`、`review`、`general`）、支持 `context_files` 自动截断与二进制/缺失告警、`--output-schema` JSON Schema 校验、零子进程 `dry_run` 以及 JSON/Markdown 输出。
- **Stdio MCP 服务器（`astra-subagent serve` / `astra-subagent-mcp`）**：
  - 暴露 `astra_health` 与 `delegate_to_astra` 两个工具（兼容 `mcp` 2.x `MCPServer` 与 1.x `FastMCP`）。

## CLI 与 MCP 参考

### 暴露的 MCP 工具

- `astra_health() -> dict[str, Any]` — 检查本地 `codex` 可执行文件路径、版本与登录状态。
- `delegate_to_astra(prompt, mode="general", cwd=None, context_files=None, timeout_s=None, sandbox=None, dry_run=False, output_schema=None) -> dict[str, Any]` — 执行结构化推理委派任务。

### 常用 CLI 命令

```bash
astra-subagent --version
astra-subagent doctor [--check-flags] [--json]
astra-subagent dry-run --mode math_derivation --json "Derive Euler-Lagrange equation"
astra-subagent run --mode design --cwd /path/to/repo --context-file README.md "Design a lock-free ring buffer"
astra-subagent run --no-timeout --mode review --prompt-file prompt.txt --output-schema schema.json --json
astra-subagent serve                                  # 启动 stdio MCP 服务器（等同于 astra-subagent-mcp）
astra-subagent plugin install | status | uninstall    # 管理内置 Antigravity 插件
astra-subagent install-mcp --client <client> [--dry-run] [--replace]
astra-subagent uninstall-mcp --client <client> [--dry-run]
astra-subagent mcp-config --client <client>
astra-subagent config init | show | path | keys | set <key> <value> | unset <key>
```

**退出码**：`0`（成功 / dry-run）、`1`（运行失败 / doctor 异常）、`2`（参数或校验错误）、`124`（显式超时触发）。

## 配置说明

优先级（从高到低）：**CLI 参数 / 显式覆盖 > `ASTRA_*` 环境变量 > `~/.config/astra-subagent/config.json` > 内置默认值**。

| 配置项 | 环境变量 | 默认值 | 说明 |
| :--- | :--- | :--- | :--- |
| `codex_bin` | `ASTRA_CODEX_BIN` | 自动探测 | 显式指定 `codex` 路径（无效路径会抛出 `FileNotFoundError`） |
| `model` | `ASTRA_MODEL` | `gpt-6.3-astra` | Codex 模型标识 |
| `reasoning_effort` | `ASTRA_REASONING_EFFORT` | `max` | `low`、`medium`、`high`、`xhigh`、`max`、`ultra`、`persistent` |
| `speed_tier` | `ASTRA_SPEED_TIER` | `default` | `default`、`fast`、`priority` |
| `sandbox` | `ASTRA_SANDBOX` | `read-only` | `read-only`、`workspace-write`、`danger-full-access` |
| `timeout_s` | `ASTRA_TIMEOUT_S` | `null` | 可选超时秒数（`null` / `unlimited` = 不设超时上限） |
| `ephemeral` | `ASTRA_EPHEMERAL` | `true` | 是否向 `codex exec` 传入 `--ephemeral` |
| `ignore_user_config` | `ASTRA_IGNORE_USER_CONFIG` | `true` | 是否传入 `--ignore-user-config`（避免 `config.toml` 冲突并保留登录凭据） |
| `ignore_rules` | `ASTRA_IGNORE_RULES` | `true` | 是否传入 `--ignore-rules` |
| `skip_git_repo_check` | `ASTRA_SKIP_GIT_REPO_CHECK` | `true` | 是否传入 `--skip-git-repo-check` |

可通过 `ASTRA_CONFIG_FILE=/path/to/config.json` 或 `--config` 指定自定义配置文件，完整示例见 [examples/config.example.json](examples/config.example.json)。

## 与 `antigravity-bridge` 的分工

| 调用方向 | 项目 | 用途 |
| :--- | :--- | :--- |
| **Antigravity / 任意 Agent -> Codex (`gpt-6.3-astra`)** | **`astra-subagent`**（本仓库） | 将深度推理、数学推导与代码审查委派给 `codex exec`。 |
| **Codex / Claude / OpenCode -> Antigravity IDE** | [`antigravity-bridge`](https://github.com/Zhenqiang-Weng/antigravity-bridge) | 从外部编程 Agent 驱动本地正在运行的 Antigravity IDE 会话。 |

## 开发与测试

```bash
uv sync --python 3.12
uv run ruff check --no-cache src tests
uv run pytest -v                 # 单元测试与对抗测试（不消耗真实 Token）
uv run pytest tests_e2e -q       # 黑盒 E2E 测试（CI 环境自动部署临时插件）
```

## 在 Glama 上浏览与测试

访问 [Glama MCP 服务器页面](https://glama.ai/mcp/servers/Zhenqiang-Weng/astra-subagent) 即可：

- 浏览全部工具定义并查看质量评分
- 使用 [MCP Inspector](https://glama.ai/mcp/inspector) 在线检查工具结构

## 许可证

MIT — 详见 [LICENSE](LICENSE)。
