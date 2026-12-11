from .config import client, MODEL
from .prompt import get_system_prompt
from mini_claude_code.tools import TOOLS, run_bash


def agent_loop(messages: list) -> None:
    while True:
        response = client.messages.create(
            model=MODEL,
            system=get_system_prompt(),
            messages=messages, tools=TOOLS,
            max_tokens=8000
        )
        messages.append({"role": "assistant", "content": response.content})

        tool_calls = [block for block in response.content if block.type == "tool_use"]

        if not tool_calls:
            return

        results = []
        for block in tool_calls:
            print(f"\033[33m$ {block.input['command']}\033[0m")
            output = run_bash(block.input["command"])
            print(output[:200])
            results.append({
                "type": "tool_result",
                "tool_use_id": block.id,
                "content": output
            })
        messages.append({"role": "user", "content": results})
