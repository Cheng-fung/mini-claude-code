"""
职责：交互式命令行
"""

import threading
import time
from typing import Any

from mini_claude_code.team import BUS
from mini_claude_code.mcp import close_all_mcp_clients

try:
    import readline

    readline.parse_and_bind("set bind-tty-special-chars off")
    readline.parse_and_bind("set input-meta on")
    readline.parse_and_bind("set output-meta on")
    readline.parse_and_bind("set convert-meta off")
except ImportError:
    pass

from prompt_toolkit import PromptSession
from prompt_toolkit.formatted_text import ANSI
from prompt_toolkit.patch_stdout import patch_stdout

from mini_claude_code.loop import agent_loop, update_context
from mini_claude_code.safety import HookEvent, trigger_hooks
from mini_claude_code.tasks import has_cron_queue, start_cron_scheduler

agent_lock = threading.Lock()


def _print_turn_assistant_text(messages: list[dict[str, Any]], turn_start: int) -> None:
    turn_messages = messages[turn_start:] if turn_start < len(messages) else messages[-1:]

    for msg in turn_messages:
        if msg.get("role") != "assistant":
            continue
        response_content = msg["content"]
        if isinstance(response_content, list):
            for block in response_content:
                if isinstance(block, dict) and block.get("type") == "text":
                    print(block.get("text", ""))
                elif getattr(block, "type", None) == "text":
                    print(getattr(block, "text", ""))
        elif isinstance(response_content, str):
            print(response_content)


def run_agent_turn_locked(history: list[dict[str, Any]], user_query: str | None = None) -> None:
    turn_start = len(history)
    if user_query is not None:
        trigger_hooks(HookEvent.USER_PROMPT_SUBMIT, user_query)
        history.append({"role": "user", "content": user_query})
    context = update_context()
    agent_loop(history, context)
    _print_turn_assistant_text(history, turn_start)
    print()


def queue_processor_loop(history: list[dict[str, Any]]) -> None:
    while True:
        time.sleep(0.2)
        if not has_cron_queue() and not BUS.has_inbox('lead'):
            continue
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
    print("\033[35m[queue processor] started\033[0m")

    try:
        with patch_stdout(raw=True):
            while True:
                try:
                    user_input = session.prompt(ANSI("\033[36mmini-cc >> \033[0m"))
                except EOFError, KeyboardInterrupt:
                    break

                if not user_input.strip():
                    continue

                if user_input.strip().lower() in ("exit", "q"):
                    break

                with agent_lock:
                    run_agent_turn_locked(history, user_input)
    finally:
        close_all_mcp_clients()
