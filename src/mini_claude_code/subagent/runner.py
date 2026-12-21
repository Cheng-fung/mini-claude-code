"""
职责：隔离上下文的子 Agent 执行器（task 工具）。

子 Agent 拥有独立的 messages 历史与精简工具集（仅含 bash/文件工具，不含 task 防止无限递归），
仍受全局 PreToolUse / PostToolUse Hook 约束，执行完毕后只把最终文本结论返回主会话，避免污染主上下文。
"""

from collections.abc import Callable
from typing import Any

from anthropic.types import ToolUseBlock

from mini_claude_code.config import MAX_TOKENS, MODEL, client
from mini_claude_code.prompt import get_subagent_prompt
from mini_claude_code.safety import HookEvent, trigger_hooks
from mini_claude_code.tools import (
    BASH_TOOL,
    EDIT_TOOL,
    GLOB_TOOL,
    READ_TOOL,
    WRITE_TOOL,
    run_bash,
    run_edit,
    run_glob,
    run_read,
    run_write,
)

# 子 Agent 仅暴露基础读写与 shell 工具，刻意剔除 task/team/mcp 等编排工具以防递归膨胀
SUB_TOOLS = [BASH_TOOL, EDIT_TOOL, GLOB_TOOL, READ_TOOL, WRITE_TOOL]

SUB_HANDLERS: dict[str, Callable[..., str]] = {
    BASH_TOOL["name"]: run_bash,
    EDIT_TOOL["name"]: run_edit,
    GLOB_TOOL["name"]: run_glob,
    READ_TOOL["name"]: run_read,
    WRITE_TOOL["name"]: run_write,
}

TASK_TOOL = {
    "name": "task",
    "description": "Launch a subagent to handle a complex subtask. Returns only the final conclusion.",
    "input_schema": {
        "type": "object",
        "properties": {
            "description": {"type": "string"},
        },
        "required": ["description"],
    },
}


def extract_text(content: Any) -> str:
    if not isinstance(content, list):
        return str(content)

    result = []
    for b in content:
        if getattr(b, "type", None) == "text":
            result.append(getattr(b, "text", ""))

    return "\n".join(result) if result else ""


def spawn_subagent(description: str) -> str:
    print("\n\033[35m[Subagent spawned]\033[0m")
    messages: list[dict[str, Any]] = [{"role": "user", "content": description}]
    for _ in range(30):
        response = client.messages.create(
            model=MODEL,
            system=get_subagent_prompt(),
            messages=messages,
            tools=SUB_TOOLS,
            max_tokens=MAX_TOKENS,
        )
        messages.append({"role": "assistant", "content": response.content})
        tool_calls: list[ToolUseBlock] = [
            block for block in response.content if block.type == "tool_use"
        ]
        if not tool_calls:
            break

        results = []
        for block in tool_calls:
            blocked = trigger_hooks(HookEvent.PRE_TOOL_USE, block)
            if blocked:
                results.append(
                    {"type": "tool_result", "tool_use_id": block.id, "content": str(blocked)}
                )
                continue

            handler = SUB_HANDLERS.get(block.name, None)
            try:
                output = handler(**block.input) if handler else f"Unknown: {block.name}"
            except Exception as e:  # noqa: BLE001
                output = f"Error: {e}"

            trigger_hooks(HookEvent.POST_TOOL_USE, block, output)
            print(f"  \033[90m[sub] {block.name}: {str(output)[:100]}\033[0m")
            results.append({"type": "tool_result", "tool_use_id": block.id, "content": output})

        messages.append({"role": "user", "content": results})

    result = extract_text(messages[-1]["content"])

    if not result:
        for m in reversed(messages):
            if m["role"] == "assistant":
                result = extract_text(m["content"])
                if result:
                    break

    if not result:
        result = "Subagent stopped after 30 turns without final answer."

    print("\033[35m[Subagent done]\033[0m")

    return result
