"""
职责：交互式命令行
"""
from mini_claude_code.loop import agent_loop


def main():
    history: list = []
    while True:
        try:
            user_input = input("\033[36ms01 >> \033[0m")
        except (EOFError, KeyboardInterrupt):
            break

        if not user_input.strip():
            continue

        if user_input.strip().lower() in ("exit", "q"):
            break

        history.append({"role": "user", "content": user_input})
        agent_loop(history)
        for block in history[-1]["content"]:
            if block.type == "text":
                print(block.text)
