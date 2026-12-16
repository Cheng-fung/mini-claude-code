"""
职责：交互式命令行
"""

from typing import Any

try:
    import readline

    readline.parse_and_bind("set bind-tty-special-chars off")
    readline.parse_and_bind("set input-meta on")
    readline.parse_and_bind("set output-meta on")
    readline.parse_and_bind("set convert-meta off")
except ImportError:
    pass

from mini_claude_code.loop import agent_loop, update_context
from mini_claude_code.safety import HookEvent, trigger_hooks


def main():
    history: list[dict[str, Any]] = []
    while True:
        try:
            user_input = input("\033[36mmini-cc >> \033[0m")
        except EOFError, KeyboardInterrupt:
            break

        if not user_input.strip():
            continue

        if user_input.strip().lower() in ("exit", "q"):
            break

        turn_start = len(history)
        trigger_hooks(HookEvent.USER_PROMPT_SUBMIT, user_input)
        history.append({"role": "user", "content": user_input})
        context = update_context()
        agent_loop(history, context)

        turn_messages = history[turn_start:] if turn_start < len(history) else history[-1:]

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

        print()
