"""
职责：会话级轻量任务规划工具（todo_write），配合 loop.py 的 3 轮未更新催促机制保持执行节奏。
"""

import ast
import json
from enum import StrEnum
from typing import Any, TypedDict


class TodoStatus(StrEnum):
    PENDING = "pending"
    IN_PROGRESS = "in_progress"
    COMPLETED = "completed"


TODO_TOOL: dict[str, Any] = {
    "name": "todo_write",
    "description": "Create and manage a task list for your current coding session.",
    "input_schema": {
        "type": "object",
        "properties": {
            "todos": {
                "type": "array",
                "items": {
                    "type": "object",
                    "properties": {
                        "content": {"type": "string"},
                        "status": {"type": "string", "enum": [s.value for s in TodoStatus]},
                    },
                    "required": ["content", "status"],
                },
            }
        },
        "required": ["todos"],
    },
}


class TodoItem(TypedDict):
    content: str
    status: TodoStatus


def _normalize_todos(todos: Any) -> tuple[list[TodoItem] | None, str | None]:
    """容错解析模型可能传入的 JSON/Python 字面量字符串形式 todos，并校验每项字段与状态枚举。"""
    if isinstance(todos, str):
        try:
            todos = json.loads(todos)
        except json.JSONDecodeError:
            try:
                todos = ast.literal_eval(todos)
            except SyntaxError, ValueError:
                return None, "Error: todos must be a list or JSON array string"

    if not isinstance(todos, list):
        return None, "Error: todos must be a list"

    for i, t in enumerate(todos):
        if not isinstance(t, dict):
            return None, f"Error: todos[{i}] must be a dict"
        if not all(k in t for k in ("content", "status")):
            return None, f"Error: todos[{i}] missing 'content' or 'status'"
        if t["status"] not in TodoStatus:
            return None, f"Error: todos[{i}] has invalid status '{t['status']}'"

    return todos, None


CURRENT_TODOS: list[TodoItem] = []
STATUS_ICONS = {
    TodoStatus.PENDING: "",
    TodoStatus.IN_PROGRESS: "\033[36m▸\033[0m",
    TodoStatus.COMPLETED: "\033[32m✓\033[0m",
}


def run_todo_write(todos: Any) -> str:
    normalized, error = _normalize_todos(todos)

    if error is not None or normalized is None:
        return error or "Error: invalid todos"

    CURRENT_TODOS.clear()
    CURRENT_TODOS.extend(normalized)

    lines = ["\n\033[33m## Current Tasks\033[0m"]
    for todo in CURRENT_TODOS:
        icon = STATUS_ICONS[todo["status"]]
        lines.append(f"  {icon} {todo['content']}")
    print("\n".join(lines))

    return f"Updated {len(CURRENT_TODOS)} tasks"
