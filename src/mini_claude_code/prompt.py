"""
职责：系统提示词动态组装与确定性缓存。

设计要点：
- 静态前缀（身份、环境、工作目录、各能力段落）固定排在前面，动态状态（skills / memory / mcp / teammates）
  统一追加在末尾，最大化命中底层 LLM 的 Prompt Prefix Cache。
- 本模块刻意不导入 team 或 tools.registry，活跃队友与启用工具列表由上层 loop.py 注入，杜绝循环依赖。
"""

import json
import os
from typing import TypedDict

from mini_claude_code.config import WORKDIR, MCP_CONFIG_FILE_NAME
from mini_claude_code.context import read_memory_index
from mini_claude_code.mcp import list_configured_mcp_servers, list_connected_mcp_servers
from mini_claude_code.skills import list_skills


class PromptContext(TypedDict):
    enabled_tools: list[str]
    workspace: str
    skills: str
    memories: str
    mcp_servers: list[str]
    available_mcp_servers: list[str]
    active_teammates: list[str]


_ENVIRONMENT_TEXT = (
    "Windows: the bash tool runs through cmd.exe; use cmd.exe syntax, not Unix "
    "Bash or PowerShell syntax"
    if os.name == "nt"
    else "Unix-like: the bash tool runs the system shell"
)

PROMPT_SECTIONS: dict[str, str] = {
    "identity": "You are a coding agent.",
    "environment": _ENVIRONMENT_TEXT,
    "workspace": f"Working directory: {WORKDIR}",
    "planning": "Before starting any multi-step task, use todo_write to plan your steps. Update status as you go.",
    "subagent": "For complex sub-problems or broad codebase exploration, use the task tool to spawn a subagent.",
    "compaction": (
        "When the conversation gets long, or you finish a major phase, "
        "call the compact tool with a focus to summarize earlier history and free context space."
    ),
    "tasks": (
        "For large multi-phase work or tasks with explicit dependencies that must survive compaction, "
        "use create_task, list_tasks, get_task, claim_task, and complete_task to manage the persistent task board."
    ),
    "background": (
        "For slow shell commands (installs, builds, test suites, long waits), pass run_in_background=true on bash. "
        "The tool returns immediately and the result will arrive later in a <task_notification> block."
    ),
    "cron": (
        "Use schedule_cron, list_crons, and cancel_cron to manage recurring "
        "or one-shot scheduled prompts (5-field cron: minute hour dom month dow)."
    ),
    "team": (
        "For parallel workstreams, use spawn_teammate to launch autonomous background teammate agents, "
        "send_message to communicate with them, and check_inbox to read teammate updates. "
        "Teammates can list, auto-claim, and complete unblocked tasks from the task board while idle, "
        "and exit on idle timeout or request_shutdown. "
        "Use request_plan and review_plan to approve or reject teammate plans by request_id."
    ),
    "worktree": (
        "For isolated parallel development, use create_worktree to create a dedicated git worktree "
        "(optionally bound to a task_id), keep_worktree to preserve a branch for review, "
        "and remove_worktree to clean up after verifying no uncommitted or unmerged work will be lost."
    ),
    "mcp": (
        f"Use connect_mcp to connect configured MCP servers from {MCP_CONFIG_FILE_NAME} and dynamically discover "
        "tools prefixed with mcp__{server}__{tool}. Use disconnect_mcp when done."
    ),
    "skills": "Use load_skill to get full details when needed.",
    "memory": "Relevant memories may be injected into the user message. Respect user preferences from memory.",
}


def build_context(enabled_tools: list[str], active_teammates: list[str] | None = None) -> PromptContext:
    raw_skills = list_skills()
    skills = raw_skills if raw_skills != "(no skills found)" else ""
    return {
        "enabled_tools": sorted(enabled_tools),
        "workspace": str(WORKDIR),
        "skills": skills,
        "memories": read_memory_index(),
        "available_mcp_servers": list_configured_mcp_servers(),
        "mcp_servers": list_connected_mcp_servers(),
        "active_teammates": active_teammates or []
    }


def _collect_sections(context: PromptContext) -> list[tuple[str, str]]:
    """按“稳定静态前缀 → 易变动态尾部”的顺序收集提示词段落。"""
    sections = [
        ("identity", PROMPT_SECTIONS["identity"]),
        ("environment", PROMPT_SECTIONS["environment"]),
        ("workspace", f"Working directory: {context.get('workspace', WORKDIR)}"),
    ]

    enabled_tools_list = context.get("enabled_tools", [])
    if enabled_tools_list:
        sections.append(("tools", f"Available tools: {', '.join(enabled_tools_list)}."))
    enabled_tools = set(enabled_tools_list)
    if "todo_write" in enabled_tools:
        sections.append(("planning", PROMPT_SECTIONS["planning"]))
    if "task" in enabled_tools:
        sections.append(("subagent", PROMPT_SECTIONS["subagent"]))
    if "compact" in enabled_tools:
        sections.append(("compaction", PROMPT_SECTIONS["compaction"]))
    if "create_task" in enabled_tools:
        sections.append(("tasks", PROMPT_SECTIONS["tasks"]))
    if "bash" in enabled_tools:
        sections.append(("background", PROMPT_SECTIONS["background"]))
    if "schedule_cron" in enabled_tools:
        sections.append(("cron", PROMPT_SECTIONS["cron"]))
    if "spawn_teammate" in enabled_tools:
        sections.append(("team", PROMPT_SECTIONS["team"]))
    if "create_worktree" in enabled_tools:
        sections.append(("worktree", PROMPT_SECTIONS["worktree"]))
    if "connect_mcp" in enabled_tools:
        sections.append(("mcp", PROMPT_SECTIONS["mcp"]))
    skills = context.get("skills") or None
    if skills is not None and "load_skill" in enabled_tools:
        sections.append(("skills", f"Skills available:\n{skills}\n{PROMPT_SECTIONS['skills']}"))
    memories = context.get("memories") or None
    if memories is not None:
        sections.append(("memory", f"Memories available:\n{memories}\n{PROMPT_SECTIONS['memory']}"))
    available_mcp = context.get("available_mcp_servers")
    connected_mcp = context.get("mcp_servers")
    mcp_lines: list[str] = []
    if available_mcp:
        mcp_lines.append(f"Configured MCP servers ({MCP_CONFIG_FILE_NAME}): {', '.join(available_mcp)}")
    if connected_mcp:
        mcp_lines.append(f"Connected MCP servers: {', '.join(connected_mcp)}")
    if mcp_lines:
        sections.append(("mcp_servers", "\n".join(mcp_lines)))
    teammates = context.get("active_teammates")
    if teammates:
        sections.append(("active_teammates", f"Active teammates: {', '.join(teammates)}"))
    return sections


def assemble_system_prompt(context: PromptContext) -> tuple[str, str]:
    sections = _collect_sections(context)
    section_names = []
    section_contents = []
    for name, section in sections:
        section_names.append(name)
        section_contents.append(section)
    return (
        ", ".join(name for name in section_names),
        "\n\n".join(section for section in section_contents),
    )


_last_context_key: str | None = None
_last_prompt: str | None = None


def get_system_prompt(context: PromptContext) -> str:
    """对 context 做排序序列化作为缓存键，上下文未变化时直接复用上次组装结果。"""
    global _last_context_key, _last_prompt
    key = json.dumps(context, sort_keys=True, ensure_ascii=False, default=str)
    if key == _last_context_key and _last_prompt is not None:
        print("\033[90m[cache hit] system prompt unchanged\033[0m")
        return _last_prompt
    _last_context_key = key
    sections, _last_prompt = assemble_system_prompt(context)
    print(f"\033[32m[assembled] sections: {sections}\033[0m")
    return _last_prompt or ""


def get_subagent_prompt() -> str:
    return "\n\n".join(
        [
            f"{PROMPT_SECTIONS['identity']}",
            f"{PROMPT_SECTIONS['environment']}",
            f"{PROMPT_SECTIONS['workspace']}",
            "Complete the task you were given, then return a concise summary. "
            + "Do not delegate further. ",
        ]
    )
