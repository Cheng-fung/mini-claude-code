"""
职责：文件持久化 DAG 任务板（.tasks/task_*.json）。

支持显式前置依赖（blocked_by）、所有权认领（owner）与 Git Worktree 绑定（worktree）；
所有状态变更均在 _task_lock 保护下原子读写，防止多 Teammate 并发抢领同一任务。
"""

import json
import random
import threading
import time
from dataclasses import asdict, dataclass
from enum import StrEnum
from pathlib import Path

from mini_claude_code.config import TASKS_DIR

_task_lock = threading.Lock()


class TaskStatus(StrEnum):
    PENDING = "pending"
    IN_PROGRESS = "in_progress"
    COMPLETED = "completed"


@dataclass
class Task:
    id: str
    subject: str
    description: str
    status: TaskStatus
    blocked_by: list[str]
    owner: str | None = None
    worktree: str | None = None


def _task_path(task_id: str) -> Path:
    base = TASKS_DIR.resolve()
    path = (TASKS_DIR / f"{task_id}.json").resolve()
    if not path.is_relative_to(base):
        raise ValueError(f"Invalid task_id: {task_id}")
    return path


def save_task(task: Task):
    TASKS_DIR.mkdir(exist_ok=True, parents=True)
    path = _task_path(task.id)
    path.write_text(json.dumps(asdict(task), indent=2, ensure_ascii=False), encoding="utf-8")


def load_task(task_id: str) -> Task:
    path = _task_path(task_id)
    raw = path.read_text(encoding="utf-8")
    data = json.loads(raw)
    return Task(**data)


def create_task(subject: str, description: str = "", blocked_by: list[str] | None = None) -> Task:
    task_id = f"task_{time.time_ns()}_{random.randint(0, 9999):04d}"
    blocked_by = list(blocked_by) if blocked_by else []
    task = Task(
        id=task_id,
        subject=subject,
        description=description,
        status=TaskStatus.PENDING,
        blocked_by=blocked_by,
    )
    save_task(task)
    return task


def list_tasks() -> list[Task]:
    if not TASKS_DIR.exists():
        return []

    return [
        Task(**json.loads(path.read_text(encoding="utf-8")))
        for path in sorted(TASKS_DIR.glob("task_*.json"), key=lambda t: t.name)
    ]


def get_task(task_id: str) -> str:
    task = load_task(task_id)
    return json.dumps(asdict(task), indent=2, ensure_ascii=False)


def can_start(task_id: str) -> bool:
    task = load_task(task_id)
    if task.status != TaskStatus.PENDING:
        return False
    for dep_id in task.blocked_by:
        if not _task_path(dep_id).exists():
            return False
        if load_task(dep_id).status != TaskStatus.COMPLETED:
            return False

    return True


def claim_task(task_id: str, owner: str = "agent") -> str:
    """线程安全地认领处于 pending 且全部前置依赖已完成的任务。"""
    with _task_lock:
        task = load_task(task_id)

        if task.status != TaskStatus.PENDING:
            return f"Task {task_id} is {task.status}, cannot claim"
        if task.owner:
            return f"Task {task_id} already owned by {task.owner}"
        if not can_start(task_id):
            deps = [
                dep
                for dep in task.blocked_by
                if _task_path(dep).exists() and load_task(dep).status != TaskStatus.COMPLETED
            ]
            missing = [dep for dep in task.blocked_by if not _task_path(dep).exists()]
            parts = []
            if deps:
                parts.append(f"Blocked by: {deps}")
            if missing:
                parts.append(f"missing deps: {missing}")
            return "Cannot start — " + ", ".join(parts)

        task.owner = owner
        task.status = TaskStatus.IN_PROGRESS
        save_task(task)
        task_id = task.id
        task_subject = task.subject
    print(f"  \033[36m[claim] {task_subject} → in_progress (owner: {owner})\033[0m")
    return f"Claimed {task_id} ({task_subject})"


def complete_task(task_id: str) -> str:
    with _task_lock:
        task = load_task(task_id)
        if task.status != TaskStatus.IN_PROGRESS:
            return f"Task {task_id} is {task.status}, cannot complete"
        task.status = TaskStatus.COMPLETED
        save_task(task)
        task_subject = task.subject
        unblocked = [
            t.subject
            for t in list_tasks()
            if t.status == TaskStatus.PENDING and task_id in t.blocked_by and can_start(t.id)
        ]
    print(f"  \033[32m[complete] {task_subject} ✓\033[0m")
    msg = f"Completed {task_id} ({task_subject})"
    if not unblocked:
        return msg
    print(f"  \033[33m[unblocked] {', '.join(unblocked)}\033[0m")
    return msg + f"\nUnblocked: {', '.join(unblocked)}"


def scan_unclaimed_tasks() -> list[Task]:
    """扫描所有待办、无人认领且依赖全部解除的任务，供 Teammate 空闲自领。"""
    with _task_lock:
        tasks = list_tasks()
        return [
            t for t in tasks if t.status == TaskStatus.PENDING and not t.owner and can_start(t.id)
        ]


def bind_task_to_worktree(task_id: str, worktree_name: str) -> None:
    with _task_lock:
        task = load_task(task_id)
        task.worktree = worktree_name
        save_task(task)
    print(f"  \033[33m[bind] {task.subject} → worktree:{worktree_name}\033[0m")


CREATE_TASK_TOOL = {
    "name": "create_task",
    "description": "Create a new task with optional blocked_by dependencies.",
    "input_schema": {
        "type": "object",
        "properties": {
            "subject": {"type": "string"},
            "description": {"type": "string"},
            "blocked_by": {
                "type": "array",
                "items": {
                    "type": "string",
                },
            },
        },
        "required": ["subject"],
    },
}


def run_create_task(
    subject: str, description: str = "", blocked_by: list[str] | None = None
) -> str:
    task = create_task(subject=subject, description=description, blocked_by=blocked_by)
    deps = f" (Blocked by: {', '.join(blocked_by)})" if blocked_by else ""
    print(f"  \033[34m[create] {task.subject}{deps}\033[0m")
    return f"task_id {task.id} ({task.subject}){deps}"


LIST_TASKS_TOOL = {
    "name": "list_tasks",
    "description": "List all tasks with status, owner, and dependencies.",
    "input_schema": {
        "type": "object",
        "properties": {},
        "required": [],
    },
}


def run_list_tasks() -> str:
    tasks = list_tasks()
    if not tasks:
        return "No tasks. Use create_task to add some."

    icons = {TaskStatus.PENDING: "○", TaskStatus.IN_PROGRESS: "●", TaskStatus.COMPLETED: "✓"}
    lines = []
    for task in tasks:
        deps = f" (Blocked by: {', '.join(task.blocked_by)})" if task.blocked_by else ""
        owner = f" [{task.owner}]" if task.owner else ""
        lines.append(
            f"  {icons.get(task.status)} {task.id}: {task.subject} [{task.status}]{owner}{deps}{f' (wt:{task.worktree})' if task.worktree else ''}"
        )
    return "\n".join(lines)


GET_TASK_TOOL = {
    "name": "get_task",
    "description": "Get full details of a specific task by ID.",
    "input_schema": {
        "type": "object",
        "properties": {"task_id": {"type": "string"}},
        "required": ["task_id"],
    },
}


def run_get_task(task_id: str) -> str:
    try:
        return get_task(task_id)
    except FileNotFoundError:
        return f"Error: Task {task_id} not found"
    except ValueError:
        return f"Error: Invalid task_id {task_id}"


CLAIM_TASK_TOOL = {
    "name": "claim_task",
    "description": "Claim a pending task. Sets owner, changes status to in_progress.",
    "input_schema": {
        "type": "object",
        "properties": {"task_id": {"type": "string"}},
        "required": ["task_id"],
    },
}


def run_claim_task(task_id: str, owner: str = "agent") -> str:
    try:
        return claim_task(task_id, owner)
    except FileNotFoundError:
        return f"Error: Task {task_id} not found"
    except ValueError:
        return f"Error: Invalid task_id {task_id}"


COMPLETE_TASK_TOOL = {
    "name": "complete_task",
    "description": "Complete an in-progress task. Reports unblocked downstream tasks.",
    "input_schema": {
        "type": "object",
        "properties": {"task_id": {"type": "string"}},
        "required": ["task_id"],
    },
}


def run_complete_task(task_id: str) -> str:
    try:
        return complete_task(task_id)
    except FileNotFoundError:
        return f"Error: Task {task_id} not found"
    except ValueError:
        return f"Error: Invalid task_id {task_id}"
