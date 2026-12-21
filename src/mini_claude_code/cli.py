"""
职责：交互式命令行入口（REPL）。

负责：
- 使用 prompt_toolkit + patch_stdout 保证后台线程日志不会打断用户输入行
- 通过 agent_lock 互斥协调用户交互与后台 queue_processor_loop（Cron / Teammate 收件箱自动投递）
- 处理零 Token 本地斜杠命令（/status、/clear、/help）以及退出时的 MCP 资源清理
"""

import threading
import time
from typing import Any

from mini_claude_code.config import FALLBACK_MODEL, MODEL, WORKDIR
from mini_claude_code.context import CONTEXT_LIMIT, estimate_size
from mini_claude_code.mcp import (
    close_all_mcp_clients,
    list_configured_mcp_servers,
    list_connected_mcp_servers,
)
from mini_claude_code.tasks import (
    TaskStatus,
    has_cron_queue,
    list_cron_jobs,
    list_tasks,
    start_cron_scheduler,
)
from mini_claude_code.team import BUS, list_active_teammates
from mini_claude_code.tools.registry import assemble_tool_pool

from prompt_toolkit import PromptSession
from prompt_toolkit.formatted_text import ANSI
from prompt_toolkit.patch_stdout import patch_stdout

from mini_claude_code.loop import agent_loop, update_context
from mini_claude_code.safety import HookEvent, trigger_hooks

try:
    import readline

    readline.parse_and_bind("set bind-tty-special-chars off")
    readline.parse_and_bind("set input-meta on")
    readline.parse_and_bind("set output-meta on")
    readline.parse_and_bind("set convert-meta off")
except ImportError:
    pass

agent_lock = threading.Lock()


def _print_stream_chunk(chunk: str) -> None:
    print(chunk, end="", flush=True)


def _print_status(history: list[dict[str, Any]]) -> None:
    tools, _ = assemble_tool_pool()
    tasks = list_tasks()
    pending = 0
    in_progress = 0
    completed = 0
    configured_mcp = list_configured_mcp_servers()
    connected_mcp = list_connected_mcp_servers()
    teammates = list_active_teammates()
    crons = list_cron_jobs()
    ctx_size = estimate_size(history)

    for t in tasks:
        match t.status:
            case TaskStatus.PENDING:
                pending += 1
            case TaskStatus.IN_PROGRESS:
                in_progress += 1
            case TaskStatus.COMPLETED:
                completed += 1

    model_info = f"{MODEL} (fallback: {FALLBACK_MODEL})" if FALLBACK_MODEL else MODEL
    print("\033[36m── mini-claude-code status ──\033[0m")
    print(f"  Workspace : {WORKDIR}")
    print(f"  Model     : {model_info}")
    print(f"  Tools     : {len(tools)} loaded")
    print(
        f"  MCP       : configured={configured_mcp or 'none'}, "
        f"connected={connected_mcp or 'none'}"
    )
    print(f"  Teammates : {teammates or 'none'}")
    print(
        f"  Tasks     : {len(tasks)} total "
        f"({pending} pending, {in_progress} in_progress, {completed} completed)"
    )
    print(f"  Crons     : {len(crons)} scheduled")
    print(f"  Context   : {len(history)} msgs (~{ctx_size}/{CONTEXT_LIMIT} chars)")


def _handle_local_command(cmd: str, history: list[dict[str, Any]]) -> bool:
    lower = cmd.lower()
    if lower == "/help":
        print("Local commands: /status, /clear, /help | Quit: q or exit")
        return True
    if lower == "/status":
        with agent_lock:
            _print_status(history)
        return True
    if lower == "/clear":
        with agent_lock:
            history.clear()
        print("\033[90m[cli] conversation history cleared\033[0m")
        return True
    return False


def run_agent_turn_locked(history: list[dict[str, Any]], user_query: str | None = None) -> None:
    turn_start = len(history)
    if user_query is not None:
        trigger_hooks(HookEvent.USER_PROMPT_SUBMIT, user_query)
        history.append({"role": "user", "content": user_query})
    context = update_context()
    agent_loop(history, context, on_text=_print_stream_chunk)
    print()


def queue_processor_loop(history: list[dict[str, Any]]) -> None:
    """后台空闲队列处理器：主线程未占锁时，自动将到期 Cron 或 Lead 收件箱消息投递给 Agent。"""
    while True:
        time.sleep(0.2)
        if not has_cron_queue() and not BUS.has_inbox('lead'):
            continue
        # 非阻塞抢锁：用户正在对话时让出，待空闲后再触发自动回合
        if not agent_lock.acquire(blocking=False):
            continue
        try:
            if not has_cron_queue() and not BUS.has_inbox('lead'):
                continue
            reason = "scheduled work" if has_cron_queue() else "inbox messages"
            print(f"\n  \033[35m[queue processor] delivering {reason}\033[0m")
            run_agent_turn_locked(history)
        except Exception as e:
            print(f"Error: {e}")
        finally:
            agent_lock.release()


def main():
    history: list[dict[str, Any]] = []
    BUS.clear_all()
    start_cron_scheduler()
    session = PromptSession()
    threading.Thread(target=queue_processor_loop, args=(history,), daemon=True).start()

    print(f"\033[36mmini-claude-code ready\033[0m | model={MODEL} | cwd={WORKDIR}")
    print("\033[90mType /help for local commands, q or exit to quit.\033[0m")
    print("\033[35m[queue processor] started\033[0m")

    try:
        with patch_stdout(raw=True):
            while True:
                try:
                    user_input = session.prompt(ANSI("\033[36mmini-cc >> \033[0m"))
                except EOFError, KeyboardInterrupt:
                    break

                stripped = user_input.strip()
                if not stripped:
                    continue

                if stripped.lower() in ("exit", "q"):
                    break

                if _handle_local_command(stripped, history):
                    continue

                with agent_lock:
                    run_agent_turn_locked(history, stripped)
    finally:
        close_all_mcp_clients()
