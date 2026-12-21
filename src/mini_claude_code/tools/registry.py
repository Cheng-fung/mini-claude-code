"""
职责：主 Agent 统一工具注册表与动态工具池组装。

所有内置工具在此汇总为 TOOLS / TOOL_HANDLERS（compact 由 loop.py 直接接管，不进 TOOL_HANDLERS）；
assemble_tool_pool() 每次调用都会动态合并已连接 MCP 服务的最新工具，实现热插拔发现。
"""

from collections.abc import Callable
from typing import Any

from mini_claude_code.context import COMPACT_TOOL
from mini_claude_code.mcp import MCP_TOOL_HANDLERS, MCP_TOOLS, get_mcp_tools_and_handlers
from mini_claude_code.skills import LOAD_SKILL_TOOL, load_skill
from mini_claude_code.subagent import TASK_TOOL, spawn_subagent
from mini_claude_code.tasks import (
    CRON_TOOL_HANDLERS,
    CRON_TOOLS,
    TASK_TOOL_HANDLERS,
    TASK_TOOLS,
)
from mini_claude_code.team import (
    PROTOCOL_TOOL_HANDLERS,
    PROTOCOL_TOOLS,
    TEAM_TOOL_HANDLERS,
    TEAM_TOOLS,
    WORKTREE_TOOL_HANDLERS,
    WORKTREE_TOOLS,
)
from mini_claude_code.tools import (
    BASH_TOOL,
    EDIT_TOOL,
    GLOB_TOOL,
    READ_TOOL,
    TODO_TOOL,
    WRITE_TOOL,
    run_bash,
    run_edit,
    run_glob,
    run_read,
    run_todo_write,
    run_write,
)

TOOLS = [
    BASH_TOOL,
    EDIT_TOOL,
    GLOB_TOOL,
    READ_TOOL,
    WRITE_TOOL,
    TODO_TOOL,
    TASK_TOOL,
    LOAD_SKILL_TOOL,
    COMPACT_TOOL,
    *TASK_TOOLS,
    *CRON_TOOLS,
    *TEAM_TOOLS,
    *PROTOCOL_TOOLS,
    *WORKTREE_TOOLS,
    *MCP_TOOLS,
]

TOOL_HANDLERS: dict[str, Callable[..., str]] = {
    BASH_TOOL["name"]: run_bash,
    EDIT_TOOL["name"]: run_edit,
    GLOB_TOOL["name"]: run_glob,
    READ_TOOL["name"]: run_read,
    WRITE_TOOL["name"]: run_write,
    TODO_TOOL["name"]: run_todo_write,
    TASK_TOOL["name"]: spawn_subagent,
    LOAD_SKILL_TOOL["name"]: load_skill,
    **TASK_TOOL_HANDLERS,
    **CRON_TOOL_HANDLERS,
    **TEAM_TOOL_HANDLERS,
    **PROTOCOL_TOOL_HANDLERS,
    **WORKTREE_TOOL_HANDLERS,
    **MCP_TOOL_HANDLERS,
}


def assemble_tool_pool() -> tuple[list[dict[str, Any]], dict[str, Callable[..., str]]]:
    """合并静态内置工具与当前已连接 MCP 服务的动态工具及其派发函数。"""
    mcp_tools, mcp_handlers = get_mcp_tools_and_handlers()
    return [*TOOLS, *mcp_tools], {**TOOL_HANDLERS, **mcp_handlers}
