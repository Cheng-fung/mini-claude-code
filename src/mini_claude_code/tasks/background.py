import threading
from collections.abc import Callable
from typing import Any

from mini_claude_code.tools import BASH_TOOL

_bg_counter: int = 0
background_tasks: dict[str, dict[str, str]] = {}
background_results: dict[str, str] = {}
background_lock = threading.Lock()


def is_slow_operation(tool_name: str, tool_input: dict[str, Any]) -> bool:
    if tool_name != BASH_TOOL["name"]:
        return False
    cmd = str(tool_input.get("command", "")).lower()
    commands = [
        "install",
        "build",
        "test",
        "deploy",
        "compile",
        "docker build",
        "pip install",
        "npm install",
        "cargo build",
        "pytest",
        "make",
        "uv sync",
    ]
    for c in commands:
        if c in cmd:
            return True
    return False


def should_run_background(tool_name: str, tool_input: dict[str, Any]) -> bool:
    if "run_in_background" in tool_input and tool_input["run_in_background"] is not None:
        return bool(tool_input.get("run_in_background"))
    return is_slow_operation(tool_name, tool_input)


def start_background_task(tool_use_id: str, command: str, runner: Callable[[], Any]) -> str:
    global _bg_counter

    with background_lock:
        _bg_counter += 1
        bg_id = f"bg_{_bg_counter:04d}"
        background_tasks[bg_id] = {
            "tool_use_id": tool_use_id,
            "command": command,
            "status": "running",
        }

    def worker():
        try:
            result = runner()
            status = "completed"
        except Exception as e:  # noqa: BLE001
            result = f"Error: {e}"
            status = "failed"
        with background_lock:
            background_tasks[bg_id]["status"] = status
            background_results[bg_id] = str(result)

    thread = threading.Thread(target=worker, daemon=True)
    thread.start()
    print(f"  \033[33m[background] dispatched {bg_id}: {command[:40]}\033[0m")
    return bg_id


def collect_background_results() -> list[str]:
    with background_lock:
        ready_ids = [k for k, v in background_tasks.items() if v["status"] != "running"]
        ready_items = [
            (bg_id, background_tasks.pop(bg_id), background_results.pop(bg_id))
            for bg_id in ready_ids
        ]

    notifications = []
    for bg_id, task, result in ready_items:
        summary = result[:200] if len(result) > 200 else result
        notifications.append(
            f"<task_notification>\n"
            f"  <task_id>{bg_id}</task_id>\n"
            f"  <status>{task['status']}</status>\n"
            f"  <command>{task['command']}</command>\n"
            f"  <summary>{summary}</summary>\n"
            f"</task_notification>"
        )
        print(
            f"  \033[32m[background done] {bg_id}: "
            f"{task['command'][:40]} ({len(result)} chars)\033[0m"
        )
    return notifications
