from mini_claude_code.config import MODEL, client
from mini_claude_code.prompt import get_system_prompt
from mini_claude_code.safety import check_permission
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
            print(f"\033[33m> {block.name}\033[0m")
            has_permission = check_permission(block)
            if not has_permission:
                results.append(
                    {"type": "tool_result", "tool_use_id": block.id, "content": "Permission denied"}
                )
                continue
            handler = TOOL_HANDLERS.get(block.name)

            output = handler(**block.input) if handler else f"Unknown: {block.name}"
            print(str(output)[:300])
            results.append({"type": "tool_result", "tool_use_id": block.id, "content": output})

        messages.append({"role": "user", "content": results})
