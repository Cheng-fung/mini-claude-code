from mini_claude_code.config import MODEL, client
from mini_claude_code.prompt import get_system_prompt
from mini_claude_code.safety import HookEvent, trigger_hooks
from mini_claude_code.tools import TOOL_HANDLERS, TOOLS


def agent_loop(messages: list) -> None:
    while True:
        response = client.messages.create(
            model=MODEL, system=get_system_prompt(), messages=messages, tools=TOOLS, max_tokens=8000
        )
        messages.append({"role": "assistant", "content": response.content})

        tool_calls = [block for block in response.content if block.type == "tool_use"]

        if not tool_calls:
            force = trigger_hooks(HookEvent.STOP, messages)
            if force:
                messages.append({"role": "user", "content": force})
                continue
            return

        results = []
        for block in tool_calls:
            print(f"\033[33m> {block.name}\033[0m")
            blocked = trigger_hooks(HookEvent.PRE_TOOL_USE, block)
            if blocked:
                results.append(
                    {"type": "tool_result", "tool_use_id": block.id, "content": str(blocked)}
                )
                continue

            handler = TOOL_HANDLERS.get(block.name)

            output = handler(**block.input) if handler else f"Unknown: {block.name}"
            print(str(output)[:300])
            results.append({"type": "tool_result", "tool_use_id": block.id, "content": output})
            trigger_hooks(HookEvent.POST_TOOL_USE, block, output)

        messages.append({"role": "user", "content": results})
