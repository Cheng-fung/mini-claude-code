from collections.abc import Callable

from mini_claude_code.tools.bash import BASH_TOOL, run_bash
from mini_claude_code.tools.filesystem import (
    EDIT_TOOL,
    GLOB_TOOL,
    READ_TOOL,
    WRITE_TOOL,
    run_edit,
    run_glob,
    run_read,
    run_write,
)
from mini_claude_code.tools.todo import TODO_TOOL, run_todo_write

TOOLS = [BASH_TOOL, EDIT_TOOL, GLOB_TOOL, READ_TOOL, WRITE_TOOL, TODO_TOOL]

TOOL_HANDLERS: dict[str, Callable[..., str]] = {
    BASH_TOOL["name"]: run_bash,
    EDIT_TOOL["name"]: run_edit,
    GLOB_TOOL["name"]: run_glob,
    READ_TOOL["name"]: run_read,
    WRITE_TOOL["name"]: run_write,
    TODO_TOOL["name"]: run_todo_write,
}

__all__ = ["TOOLS", "TOOL_HANDLERS"]
