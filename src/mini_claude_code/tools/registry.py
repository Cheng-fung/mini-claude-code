from collections.abc import Callable

from mini_claude_code.subagent import TASK_TOOL, spawn_subagent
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

TOOLS = [BASH_TOOL, EDIT_TOOL, GLOB_TOOL, READ_TOOL, WRITE_TOOL, TODO_TOOL, TASK_TOOL]

TOOL_HANDLERS: dict[str, Callable[..., str]] = {
    BASH_TOOL["name"]: run_bash,
    EDIT_TOOL["name"]: run_edit,
    GLOB_TOOL["name"]: run_glob,
    READ_TOOL["name"]: run_read,
    WRITE_TOOL["name"]: run_write,
    TODO_TOOL["name"]: run_todo_write,
    TASK_TOOL["name"]: spawn_subagent,
}
