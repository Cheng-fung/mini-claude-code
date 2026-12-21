# mini-claude-code

一个基于 [`learn-claude-code`](https://learn.shareai.run/en/timeline/)（`s01`–`s20`）从零演进、以**完整模块化 Python 工程结构**实现的 Coding Agent（类 Claude Code 最小完整版）。

与原教程将 20 节拆成 20 个独立单文件脚本不同，本项目从第 1 次提交起就在同一套 `src` 布局工程中增量演进，每一次 Git Commit 对应一个清晰的能力里程碑；并在教程基础上额外实现了**纯标准库真实 Stdio / Streamable HTTP (SSE) MCP 客户端**与**终端实时流式输出**。

---

## 核心特性

- **流式 ReAct 主循环**：基于 Anthropic SDK `client.messages.stream()` 实时输出回答，完整支持多轮工具调用、后台异步通知与本地队列自动投递。
- **28 个内置工具 + 动态 MCP 热插拔**：覆盖 Shell、沙箱文件系统（支持分页 `offset` 与 `cwd` 隔离）、Todo 规划、Subagent、Skills、上下文压缩、DAG 任务板、Cron 调度、多 Agent 协作、审批协议、Git Worktree 隔离与 MCP 动态接入。
- **三道安全门 + 四事件生命周期 Hook**：`PreToolUse` / `PostToolUse` / `UserPromptSubmit` / `Stop` 解耦权限校验（含黑名单、工作区越界、危险命令与破坏性 MCP 工具确认）、日志与统计。
- **四层上下文压缩 + 跨会话记忆**：按成本由低到高依次执行 `L3 落盘预算 → L1 中间裁剪 → L2 旧结果占位 → L4 全量摘要`，并自动跨会话召回、提取与整理 `.memory/` 记忆。
- **确定性 Prompt 组装与前缀缓存**：静态能力段落固定在前、易变状态（Skills / Memory / MCP / 活跃队友）追加在后，最大化命中底层 Prompt Cache。
- **三路径错误恢复**：429/529 指数退避重试与 `FALLBACK_MODEL` 降级、上下文超长触发 `reactive_compact` 急救、`max_tokens` 输出截断自动升级上限与续写。
- **多 Agent 协作与 Git Worktree 隔离**：文件消息总线、关机/计划审批阻塞门控、空闲自动认领任务板、绑定 `wt/<name>` 独立工作树并行开发。
- **零额外依赖的真实 MCP 客户端**：纯 Python 标准库手写 JSON-RPC 2.0 传输层，通过标准 `.mcp.json` 同时支持本地 `stdio` 子进程（兼容 Windows `.CMD` 解析）与远程 `Streamable HTTP`（含 `Mcp-Session-Id` 与 SSE 实时进度流）。

---

## 快速开始

### 1. 环境要求

- Python `>= 3.14`
- [`uv`](https://docs.astral.sh/uv/)（推荐包管理工具）
- 如需使用本地 `npx` / `uvx` MCP 服务，需安装对应 Node.js / `uv`

### 2. 安装依赖

```bash
uv sync
```

### 3. 配置环境变量

在项目根目录创建 `.env` 文件：

```env
ANTHROPIC_API_KEY=your_api_key_here
# 可选：自定义兼容 Anthropic 协议的代理/网关地址
# ANTHROPIC_BASE_URL=https://api.anthropic.com
MODEL_ID=claude-sonnet-4-20250514
# 可选：连续遇到 529 过载时自动降级切换的备用模型
# FALLBACK_MODEL_ID=claude-haiku-4-5-20251001
```

### 4. 配置真实 MCP 服务（可选）

在项目根目录创建 `.mcp.json`（兼容 Claude Code 格式，支持在 `args` / `env` / `url` / `headers` 中通过 `${ENV_VAR}` 引用 `.env` 中的变量）：

```json
{
  "mcpServers": {
    "filesystem": {
      "command": "npx",
      "args": ["-y", "@modelcontextprotocol/server-filesystem", "."]
    },
    "context7": {
      "type": "http",
      "url": "https://mcp.context7.com/mcp",
      "headers": {
        "CONTEXT7_API_KEY": "${CONTEXT7_API_KEY}"
      }
    }
  }
}
```

### 5. 启动与本地命令

```bash
uv run mini-claude-code
# 或
uv run python -m mini_claude_code
```

交互式终端内支持零 Token 本地斜杠命令：

| 命令 | 作用 |
| :--- | :--- |
| `/status` | 查看当前工作区、模型、已加载工具数、MCP 状态、活跃队友、任务板、Cron 与上下文体积 |
| `/clear` | 清空当前会话历史 |
| `/help` | 显示本地命令说明 |
| `q` 或 `exit` | 优雅退出并自动关闭全部已连接的 MCP 子进程/会话 |

---

## 整体架构与依赖关系

模块间保持**严格无环的有向依赖（DAG）**，核心防环约束有两条：
1. `tools/__init__.py` 只导出原子工具（`bash` / `filesystem` / `todo`），绝不反向导入上层编排模块；统一汇总放在 `tools/registry.py`。
2. `prompt.py` 不导入 `team`（因 `team/worker.py` 依赖 `prompt.PROMPT_SECTIONS`），活跃队友列表由上层 `loop.py` 注入。

```mermaid
flowchart TD
    CLI["cli.py (REPL / 本地命令 / 队列处理器)"] --> LOOP["loop.py (流式主循环 / 工具派发 / 异步注入)"]
    CLI --> MCP["mcp/ (Stdio + HTTP 真实 MCP 客户端)"]
    CLI --> TASKS["tasks/ (DAG 任务板 / 后台命令 / Cron)"]
    CLI --> TEAM["team/ (消息总线 / 审批协议 / 自主队友 / Worktree)"]

    LOOP --> REG["tools/registry.py (28 内置工具 + 动态 MCP 工具池)"]
    LOOP --> PROMPT["prompt.py (静态前缀 + 动态尾部 + 缓存)"]
    LOOP --> SAFETY["safety/ (三道安全门 + 四事件 Hook)"]
    LOOP --> CTX["context/ (四层压缩 + 跨会话记忆)"]
    LOOP --> REC["recovery.py (重试 / 降级 / 截断恢复)"]
    LOOP --> TASKS
    LOOP --> TEAM

    REG --> TOOLS["tools/ (bash / filesystem / todo)"]
    REG --> SUB["subagent/ (隔离上下文子 Agent)"]
    REG --> SKILLS["skills/ (两级按需技能加载)"]
    REG --> CTX
    REG --> TASKS
    REG --> TEAM
    REG --> MCP

    PROMPT --> SKILLS
    PROMPT --> CTX
    PROMPT --> MCP

    TEAM --> PROMPT
    TEAM --> TASKS
    TEAM --> TOOLS

    SUB --> PROMPT
    SUB --> SAFETY
    SUB --> TOOLS

    SAFETY --> TOOLS
    TASKS --> TOOLS

    TOOLS --> CFG["config.py (环境变量 / 全局路径 / Anthropic Client)"]
    CTX --> CFG
    REC --> CFG
    MCP --> CFG
```

---

## 项目目录结构

```text
src/mini_claude_code/
├── __init__.py              # 包入口，导出 main()
├── __main__.py              # 支持 python -m mini_claude_code
├── config.py                # 环境变量加载、Anthropic 客户端与所有运行时路径常量
├── cli.py                   # prompt_toolkit REPL、后台队列自动投递、/status 等本地命令
├── loop.py                  # 核心流式 ReAct 主循环、工具调度、异步事件与记忆注入
├── prompt.py                # 系统提示词分段组装（静态前缀 + 动态尾部）与缓存
├── recovery.py              # 三路径错误恢复状态机与指数退避重试
├── tools/
│   ├── __init__.py          # 仅导出原子工具（保持无环叶子边界）
│   ├── bash.py              # Shell 命令执行（支持 cwd 隔离与跨编码解码）
│   ├── filesystem.py        # safe_path 沙箱与 read_file / write_file / edit_file / glob
│   ├── todo.py              # 会话级轻量 todo_write 规划工具
│   └── registry.py          # 全局 TOOLS / TOOL_HANDLERS 与动态 assemble_tool_pool()
├── safety/
│   ├── permissions.py       # Deny List、路径越界、高危命令与破坏性 MCP 工具确认
│   └── hooks.py             # 四事件 Hook 注册表与默认 Hook 实现
├── subagent/
│   └── runner.py            # 独立消息历史与精简工具集的子 Agent（task 工具）
├── skills/
│   └── loader.py            # skills/*/SKILL.md Frontmatter 扫描与按需全文加载
├── context/
│   ├── compaction.py        # L1-L4 四层上下文压缩、transcript 存档与 reactive_compact
│   └── memory.py            # 跨会话 .memory/ 记忆召回、提取、合并整理与索引维护
├── tasks/
│   ├── board.py             # .tasks/task_*.json 持久化 DAG 任务板与并发认领锁
│   ├── background.py        # 慢命令识别、后台异步线程执行与 <task_notification> 汇总
│   └── cron.py              # 5 字段 Cron 解析/校验、持久化存储与后台调度线程
├── team/
│   ├── bus.py               # .mailboxes/{agent}.jsonl 线程安全文件消息总线
│   ├── protocols.py         # request_id 驱动的关机/计划审批协议状态机
│   ├── worker.py            # 自主 Teammate 线程（WORK → IDLE → SHUTDOWN + 审批门控）
│   └── worktree.py          # Git Worktree 创建、任务绑定、安全删除检查与事件审计
└── mcp/
    ├── transport.py         # 纯标准库 JSON-RPC 2.0 传输层（Stdio + Streamable HTTP/SSE）
    └── client.py            # MCP 握手、分页发现、工具调用格式化、.mcp.json 与退出清理
```

---

## 代码阅读指南（推荐顺序）

如果你想快速读懂整个项目，建议按以下 5 步自顶向下阅读：

1. **看懂主干流程**：先读 [`cli.py`](src/mini_claude_code/cli.py) 的 `main()` → `run_agent_turn_locked()`，再读 [`loop.py`](src/mini_claude_code/loop.py) 的 `agent_loop()`，理解一轮对话从输入到流式输出、工具循环与退出的完整闭环。
2. **看懂工具与安全**：读 [`tools/registry.py`](src/mini_claude_code/tools/registry.py) 了解工具如何汇总与动态合并 MCP；再读 [`safety/hooks.py`](src/mini_claude_code/safety/hooks.py) 与 [`safety/permissions.py`](src/mini_claude_code/safety/permissions.py) 了解 `PreToolUse` 如何零侵入地拦截工具调用。
3. **看懂上下文与稳定性**：依次读 [`prompt.py`](src/mini_claude_code/prompt.py)（缓存前缀策略）、[`context/compaction.py`](src/mini_claude_code/context/compaction.py)（四层压缩顺序）、[`context/memory.py`](src/mini_claude_code/context/memory.py)（召回/提取/整理）与 [`recovery.py`](src/mini_claude_code/recovery.py)（三路径恢复）。
4. **看懂任务与异步调度**：读 [`subagent/runner.py`](src/mini_claude_code/subagent/runner.py)、[`skills/loader.py`](src/mini_claude_code/skills/loader.py)，再读 [`tasks/`](src/mini_claude_code/tasks/) 下的任务板、后台命令和 Cron 调度器。
5. **看懂多 Agent 与真实 MCP**：读 [`team/`](src/mini_claude_code/team/) 理解 Lead 与后台 Teammate 如何通过消息总线、审批门控和 Git Worktree 并行协作；最后读 [`mcp/transport.py`](src/mini_claude_code/mcp/transport.py) 与 [`mcp/client.py`](src/mini_claude_code/mcp/client.py) 了解纯标准库如何直接对接真实 MCP 服务。

---

## 演进路线（基于 Git 提交历史）

本仓库完整保留了从零开始的每一次增量提交。你可以使用 `git show <commit>` 查看某一步的精准代码变化，或用 `git checkout <commit>` 回到任意教学阶段运行体验：

| 步骤 | Commit | 提交说明 | 核心模块与关键知识点 |
| :--- | :--- | :--- | :--- |
| Init | `47dc762` | `chore: initial commit` | 初始化 `uv` + `src` 布局 Python 工程与基础依赖 |
| **s01** | `ce1d96a` | `feat(loop): implement core agent loop with bash tool` | `config.py`, `loop.py`, `cli.py`, `tools/bash.py`：最小 ReAct 循环 + `bash` 工具 |
| **s02** | `cc8b204` | `feat(tools): add filesystem tools and handler dispatch map` | `tools/filesystem.py`：`safe_path` 沙箱、`read/write/edit/glob` 与派发表 |
| **s03** | `b53a4a7` | `feat(safety): add three-gate permission pipeline before tool execution` | `safety/permissions.py`：Deny List → 规则匹配 → 人工交互三道安全门 |
| **s04** | `8cec597` | `feat(safety): add lifecycle hook system and migrate permission gate` | `safety/hooks.py`：四事件生命周期 Hook，并将权限校验迁移为 `PreToolUse` Hook |
| **s05** | `ef1c0da` | `feat(tools): add todo_write planning tool and nag reminder` | `tools/todo.py`, `loop.py`：会话级 `todo_write` 规划与连续 3 轮未更新催促提醒 |
| **s06** | `c1a69de` | `feat(subagent): add isolated subagent runner and split tool registry` | `subagent/runner.py`, `tools/registry.py`：拆分工具注册表，实现独立上下文 `task` 子 Agent |
| **s07** | `3abdb03` | `feat(skills): add two-level on-demand skill loader` | `skills/loader.py`：两级按需加载 `skills/*/SKILL.md`（常驻目录 + `load_skill` 全文） |
| **s08** | `2a0b564` | `feat(context): add four-layer context compaction pipeline` | `context/compaction.py`：L1–L4 四层上下文压缩与手动 `compact` 工具 |
| **s09** | `badbc1f` | `feat(context): add persistent cross-session memory system` | `context/memory.py`：`.memory/` 持久化记忆的召回、提取与超阈值整理 |
| **s10** | `3251fda` | `feat(prompt): add runtime prompt assembly and deterministic caching` | `prompt.py`：静态前缀 + 动态尾部的提示词组装与确定性缓存 |
| **s11** | `927bba8` | `feat(recovery): add three-path error recovery and exponential backoff` | `recovery.py`, `loop.py`：429/529 退避与降级、`reactive_compact`、`max_tokens` 续写 |
| **s12** | `64d7a60` | `feat(tasks): add file-persisted DAG task board and task tools` | `tasks/board.py`：磁盘持久化 DAG 任务板与 `blocked_by` 依赖自动解锁 |
| **s13** | `611fd27` | `feat(tasks): add background task runner and notification injection` | `tasks/background.py`：慢命令后台线程异步执行与 `<task_notification>` 注入 |
| **s14** | `c250e9c` | `feat(tasks): add cron scheduler thread and idle queue processor` | `tasks/cron.py`, `cli.py`：5 字段 Cron 调度线程、持久化与 CLI 空闲队列自动投递 |
| **s15** | `3f1c3a4` | `feat(team): add file-based message bus and background teammate runner` | `team/bus.py`, `team/worker.py`, `cli.py`：JSONL 消息总线、后台队友线程与 `prompt_toolkit` |
| **s16** | `fef70a4` | `feat(team): add request-response protocols and teammate idle loop` | `team/protocols.py`, `team/worker.py`：`request_id` 关机/计划审批协议与队友空闲循环 |
| **s17** | `6e9f54a` | `feat(team): add autonomous idle polling and task board auto-claiming` | `team/worker.py`, `tasks/board.py`：并发抢锁、空闲自领任务板与 `WORK → IDLE → SHUTDOWN` |
| **s18** | `06b54bf` | `feat(team): add git worktree isolation and task binding` | `team/worktree.py`, `team/worker.py`：Git Worktree 隔离开发、任务绑定与安全清理检查 |
| Fix | `3cc66cc` | `fix(team): harden teammate lifecycle, mailbox cleanup, and background detection` | 加固队友生命周期清理、邮箱残留清理与慢命令正则识别 |
| **s19** | `7b604a0` | `feat(mcp): add MCP client, tool discovery, and dynamic tool pool` | `mcp/client.py`, `tools/registry.py`：MCP 命名归一化、`input_schema` 映射与每轮动态工具池 |
| Extra | `f9bacfc` | `feat(mcp): support real stdio and streamable HTTP MCP servers via .mcp.json` | `mcp/transport.py`, `mcp/client.py`：升级为纯标准库真实 Stdio + Streamable HTTP/SSE MCP 客户端 |
| **s20** | `c952c77` | `feat(agent): unify cross-subsystem integrations, CLI commands, and streaming output` | 跨子系统整合（破坏性 MCP 审批、队友阻塞审批门、活跃队友注入、`max_tokens` 复位、`/status` 与实时流式输出） |

---

## 运行时生成的数据目录说明

运行期间，Agent 会在当前工作目录按需生成以下状态目录/文件（建议保持在 `.gitignore` 中）：

| 路径 | 所属模块 | 说明 |
| :--- | :--- | :--- |
| `.memory/` | `context/memory.py` | 跨会话记忆文件及 `MEMORY.md` 索引 |
| `.transcripts/` | `context/compaction.py` | 执行 L4 压缩前自动归档的完整对话 `.jsonl` |
| `.task_outputs/tool-results/` | `context/compaction.py` | L3 超过阈值的单条超大工具输出落盘文件 |
| `.tasks/` | `tasks/board.py` | 持久化 DAG 任务板（`task_*.json`） |
| `.scheduled_tasks.json` | `tasks/cron.py` | `durable=True` 的持久化定时任务清单 |
| `.mailboxes/` | `team/bus.py` | Lead 与各 Teammate 的 JSONL 收件箱 |
| `.worktrees/` | `team/worktree.py` | 隔离开发的 Git Worktree 目录与 `events.jsonl` 审计日志 |
| `.mcp.json` | `mcp/client.py` | 真实 MCP 服务端配置文件（可选） |

---

## 参考与致谢

- 本项目架构与教学演进路线严格参考 [`learn-claude-code`](https://learn.shareai.run/en/timeline/)。
- 许可证见 [`LICENSE`](LICENSE)。
