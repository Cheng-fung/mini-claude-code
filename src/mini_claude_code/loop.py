from mini_claude_code.config import MODEL, client
from mini_claude_code.prompt import get_system_prompt
from mini_claude_code.tools import TOOL_HANDLERS, TOOLS


def agent_loop(messages: list) -> None:
    while True:
        response = client.messages.create(
            model=MODEL, system=get_system_prompt(), messages=messages, tools=TOOLS, max_tokens=8000
        )
        messages.append({"role": "assistant", "content": response.content})

        tool_calls = [block for block in response.content if block.type == "tool_use"]

        if not tool_calls:
            return

        results = []
        for block in tool_calls:
            handler = TOOL_HANDLERS.get(block.name)

            print(f"\033[33m> {block.name}\033[0m")
            output = handler(**block.input) if handler else f"Unknown: {block.name}"
            print(str(output)[:200])
            results.append({"type": "tool_result", "tool_use_id": block.id, "content": output})

        messages.append({"role": "user", "content": results})
