# astra-subagent

[English](README.md) | [中文](README_zh.md)

一个独立、跨项目通用的 Python 包、命令行工具（`astra-subagent`）、Stdio **MCP Server**（`astra-subagent-mcp`）以及 **Antigravity 插件**，通过本机 `codex` CLI 将架构设计、探索性推理、严格数学推导与代码/技术审查任务直接委派给 **`gpt-6.3-astra`**（默认 `reasoning_effort="max"`、`service_tier="default"`，亦支持自定义任意 Codex 模型），无需手动复制粘贴中转。

## 核心特性

- **经过验证的 `codex exec` 安全调用**：
  - 默认模型 `-m gpt-6.3-astra`、推理深度 `-c model_reasoning_effort="max"`、速度档 `-c service_tier="default"`（均支持配置文件/环境变量/命令行灵活覆盖）
  - 默认隔离参数：`--ephemeral`、`--ignore-user-config`、`--ignore-rules`、`--skip-git-repo-check`、`-s read-only`、`--color never`
  - 通过 `stdin`（`-`）安全传递多行代码/公式提示词，避免被误解析为命令行参数
  - 同时捕获 `--json` JSONL 事件流与 `-o` 最终输出文件，完整解析 Token 用量（含 `reasoning_output_tokens`）、退出码为 `0` 时的降级告警、超时进程组回收与部分输出恢复
- **结构化委派引擎**：内置 5 种任务模式（`design`、`explore`、`math_derivation`、`review`、`general`）、带截断保护的 `context_files` 加载、`--output-schema` 结构化输出约束、零子进程 `dry-run` 追踪与 JSON/Markdown 双格式输出。
- **灵活配置体系**：支持 `~/.config/astra-subagent/config.json` 持久化配置、`ASTRA_*` 环境变量与命令行参数三层覆盖，并内置 `config` 与 `mcp-config` 辅助命令。
- **内置 Antigravity 插件**：[`plugin/`](plugin/) 目录提供开箱即用的 Subagent、Skill、CLI 兜底脚本与一键安装脚本 `plugin/install.sh`。

## 快速上手

### 1. 安装（需要 Python `>=3.11` 与本机 `codex` CLI）

```bash
uv sync --python 3.12
# 或全局安装
uv tool install .
```

检查本机 `codex` 可用性与登录状态：

```bash
.venv/bin/astra-subagent doctor --json
```

### 2. 可选：安装 Antigravity 插件

```bash
./plugin/install.sh
```

### 3. 配置与接入 MCP

```bash
# 初始化与修改配置文件（~/.config/astra-subagent/config.json）
astra-subagent config init
astra-subagent config show
astra-subagent config set model gpt-6.3-astra
astra-subagent config set reasoning_effort max
astra-subagent config set timeout_s 450
astra-subagent config keys

# 打印各客户端 MCP 配置片段
astra-subagent mcp-config --client antigravity
astra-subagent mcp-config --client codex
astra-subagent mcp-config --client opencode
```

暴露的 2 个 MCP 工具：
- `astra_health()`：检测 `codex` 路径、版本与登录状态
- `delegate_to_astra(prompt, mode="general", cwd=None, context_files=None, timeout_s=None, sandbox=None, dry_run=False, output_schema=None)`：发起深度推理委派并返回结构化结果

## 常用 CLI 示例

```bash
# 零消耗预览实际执行的 codex 参数与渲染后的提示词
astra-subagent dry-run --mode math_derivation --json "Derive Euler-Lagrange equation"

# 带上下文文件执行设计/审查任务
astra-subagent run --mode review --cwd "$(pwd)" --context-file README.md --json "Audit edge cases"
```

## 测试

```bash
.venv/bin/pytest -v
```

## 开源协议

[MIT](LICENSE)
