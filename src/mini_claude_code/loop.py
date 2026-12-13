from typing import Any

from anthropic.types import ToolUseBlock

from mini_claude_code.config import MAX_TOKENS, MODEL, client
from mini_claude_code.prompt import get_system_prompt
from mini_claude_code.safety import HookEvent, trigger_hooks
from mini_claude_code.tools.registry import TODO_TOOL, TOOL_HANDLERS, TOOLS


def agent_loop(messages: list[dict[str, Any]]) -> None:
    rounds_since_todo = 0
    while True:
        response = client.messages.create(
            model=MODEL,
            system=get_system_prompt(),
            messages=messages,
            tools=TOOLS,
            max_tokens=MAX_TOKENS,
        )
        messages.append({"role": "assistant", "content": response.content})

        tool_calls: list[ToolUseBlock] = [
            block for block in response.content if block.type == "tool_use"
        ]

        if not tool_calls:
            force = trigger_hooks(HookEvent.STOP, messages)
            if force:
                messages.append({"role": "user", "content": force})
                continue
            return

        results = []
        used_todo = False
        for block in tool_calls:
            print(f"\033[33m> {block.name}\033[0m")
            blocked = trigger_hooks(HookEvent.PRE_TOOL_USE, block)
            if blocked:
                results.append(
                    {"type": "tool_result", "tool_use_id": block.id, "content": str(blocked)}
                )
                continue

            handler = TOOL_HANDLERS.get(block.name)

            try:
                output = handler(**block.input) if handler else f"Unknown: {block.name}"
            except Exception as e:  # noqa: BLE001
                output = f"Error: {e}"

            print(str(output)[:300])
            results.append({"type": "tool_result", "tool_use_id": block.id, "content": output})
            trigger_hooks(HookEvent.POST_TOOL_USE, block, output)
            if not used_todo and block.name == TODO_TOOL["name"]:
                used_todo = True

        rounds_since_todo = 0 if used_todo else rounds_since_todo + 1

        if rounds_since_todo >= 3:
            results.append({"type": "text", "text": "<reminder>Update your todos.</reminder>"})
            rounds_since_todo = 0

        messages.append({"role": "user", "content": results})
