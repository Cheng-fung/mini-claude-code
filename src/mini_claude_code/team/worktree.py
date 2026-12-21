"""
职责：Git Worktree 隔离开发管理（.worktrees/<name> + wt/<name> 分支）。

支持将独立工作树绑定到任务板 task_id，删除前自动检查未提交改动与未合并提交防止误删代码，
所有创建/保留/删除事件都会通过 _wt_lock 串行追加到 .worktrees/events.jsonl 审计日志。
"""

import json
import re
import subprocess
import threading
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any, TypedDict

from mini_claude_code.config import WORKDIR, WORKTREES_DIR
from mini_claude_code.tasks import bind_task_to_worktree, load_task

VALID_WT_NAME = re.compile(r"^[A-Za-z0-9._-]{1,64}$")
_wt_lock = threading.Lock()


def validate_worktree_name(name: str) -> str | None:
    if not name:
        return "Worktree name cannot be empty"
    if ".." in name or name == ".":
        return f"'{name}' is not a valid worktree name"
    if not VALID_WT_NAME.match(name):
        return (
            f"Invalid worktree name '{name}': "
            "only letters, digits, dots, underscores, dashes (1-64 chars)"
        )
    return None


def run_git(args: list[str], cwd: Path | None = None) -> tuple[bool, str]:
    try:
        r = subprocess.run(
            ["git", *args],
            check=False,
            cwd=cwd or WORKDIR,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=30,
        )
        out = (r.stdout + r.stderr).strip()
        return r.returncode == 0, (out[:5000] if out else "(no output)")
    except subprocess.TimeoutExpired:
        return False, "Error: git timeout"
    except (FileNotFoundError, OSError) as e:
        return False, f"Error: {e}"


def log_event(event_type: str, worktree_name: str, task_id: str = "") -> None:
    event = {
        "type": event_type,
        "worktree": worktree_name,
        "task_id": task_id,
        "ts": time.time(),
    }
    with _wt_lock:
        WORKTREES_DIR.mkdir(parents=True, exist_ok=True)
        with open(WORKTREES_DIR / "events.jsonl", "a", encoding="utf-8") as f:
            f.write(json.dumps(event, ensure_ascii=False) + "\n")


def create_worktree(name: str, task_id: str = "") -> str:
    err = validate_worktree_name(name)
    if err:
        return err

    path = WORKTREES_DIR / name
    if path.exists():
        return f"Worktree '{name}' already exists at {path}"

    if task_id:
        try:
            load_task(task_id)
        except FileNotFoundError, ValueError:
            return f"Error: Task {task_id} not found"

    WORKTREES_DIR.mkdir(parents=True, exist_ok=True)
    ok, result = run_git(["worktree", "add", str(path), "-b", f"wt/{name}", "HEAD"])
    if not ok:
        return f"Git error: {result}"

    if task_id:
        bind_task_to_worktree(task_id, name)

    log_event("create", name, task_id)
    print(f"  \033[33m[worktree] created: {name} at {path}\033[0m")
    return f"Worktree '{name}' created at {path}"


def _count_worktree_changes(name: str, path: Path) -> tuple[int, int]:
    """统计工作树未提交文件数与领先主分支 HEAD 的未合并提交数；任一检查失败返回 (-1, -1) 拒绝误删。"""
    try:
        ok1, out1 = run_git(["status", "--porcelain"], cwd=path)
        if not ok1:
            return -1, -1
        files = 0 if out1 == "(no output)" else len([l for l in out1.splitlines() if l.strip()])
        ok2, out2 = run_git(["rev-list", "--count", f"HEAD..wt/{name}"], cwd=WORKDIR)
        commits = int(out2) if ok2 and out2.isdigit() else -1
        return files, commits
    except Exception:  # noqa: BLE001
        return -1, -1


def remove_worktree(name: str, discard_changes: bool = False) -> str:
    err = validate_worktree_name(name)
    if err:
        return err
    path = WORKTREES_DIR / name
    if not path.exists():
        return f"Worktree '{name}' not found"
    if not discard_changes:
        files, commits = _count_worktree_changes(name, path)
        if files < 0 or commits < 0:
            return (
                f"Cannot verify worktree '{name}' status. "
                "Use discard_changes=true to force removal."
            )
        if files > 0 or commits > 0:
            return (
                f"Worktree '{name}' has {files} uncommitted file(s) "
                f"and {commits} unpushed commit(s). "
                "Use discard_changes=true to force removal, "
                "or keep_worktree to preserve for review."
            )

    ok, _ = run_git(["worktree", "remove", str(path), "--force"])
    if not ok:
        return f"Failed to remove worktree directory for '{name}'"
    run_git(["branch", "-D", f"wt/{name}"])
    log_event("remove", name)
    print(f"  \033[33m[worktree] removed: {name}\033[0m")
    return f"Worktree '{name}' removed"


def keep_worktree(name: str) -> str:
    err = validate_worktree_name(name)
    if err:
        return err
    path = WORKTREES_DIR / name
    if not path.exists():
        return f"Worktree '{name}' not found"
    log_event("keep", name)
    print(f"  \033[36m[worktree] kept: {name}\033[0m")
    return f"Worktree '{name}' kept for review (branch: wt/{name})"


class TeamTool(TypedDict):
    name: str
    description: str
    input_schema: dict[str, Any]


CREATE_WORKTREE_TOOL: TeamTool = {
    "name": "create_worktree",
    "description": "Create an isolated git worktree with its own branch.",
    "input_schema": {
        "type": "object",
        "properties": {"name": {"type": "string"}, "task_id": {"type": "string"}},
        "required": ["name"],
    },
}
REMOVE_WORKTREE_TOOL: TeamTool = {
    "name": "remove_worktree",
    "description": "Remove a worktree. Refuses if uncommitted changes unless discard_changes=true.",
    "input_schema": {
        "type": "object",
        "properties": {"name": {"type": "string"}, "discard_changes": {"type": "boolean"}},
        "required": ["name"],
    },
}
KEEP_WORKTREE_TOOL: TeamTool = {
    "name": "keep_worktree",
    "description": "Keep a worktree for manual review.",
    "input_schema": {
        "type": "object",
        "properties": {"name": {"type": "string"}},
        "required": ["name"],
    },
}

WORKTREE_TOOLS = [CREATE_WORKTREE_TOOL, REMOVE_WORKTREE_TOOL, KEEP_WORKTREE_TOOL]
WORKTREE_TOOL_HANDLERS: dict[str, Callable[..., str]] = {
    CREATE_WORKTREE_TOOL["name"]: create_worktree,
    REMOVE_WORKTREE_TOOL["name"]: remove_worktree,
    KEEP_WORKTREE_TOOL["name"]: keep_worktree,
}
