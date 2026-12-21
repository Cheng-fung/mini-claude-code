"""
职责：四事件生命周期 Hook 系统（UserPromptSubmit / PreToolUse / PostToolUse / Stop）。

将权限校验、调用日志、超大输出告警与会话统计解耦在工具实现之外；
PreToolUse 返回非 None 字符串即阻断该次工具执行，Stop 返回非 None 字符串可强制 Agent 继续回合。
"""

from collections.abc import Callable
from enum import StrEnum
from typing import Any

from anthropic.types import ToolUseBlock

from mini_claude_code.config import WORKDIR
from mini_claude_code.safety.permissions import UserChoice, ask_user, check_deny_list, check_rules
from mini_claude_code.tools import BASH_TOOL


class HookEvent(StrEnum):
    USER_PROMPT_SUBMIT = "UserPromptSubmit"
    PRE_TOOL_USE = "PreToolUse"
    POST_TOOL_USE = "PostToolUse"
    STOP = "Stop"


HOOKS: dict[HookEvent, list[Callable[..., str | None]]] = {event: [] for event in HookEvent}


def register_hook(event: HookEvent, callback: Callable[..., str | None]) -> None:
    HOOKS[event].append(callback)


def trigger_hooks(event: HookEvent, *args: Any) -> str | None:
    """按注册顺序执行回调；任意回调返回非 None 结果时立即短路返回（用于拦截或强制续跑）。"""
    callbacks = HOOKS.get(event, [])
    for callback in callbacks:
        result = callback(*args)
        if result is not None:
            return result

    return None


def permission_hook(block: ToolUseBlock) -> str | None:
    if block.name == BASH_TOOL["name"]:
        command = block.input.get("command", "")
        if isinstance(command, str):
            reason = check_deny_list(command)
            if reason:
                print(f"\n\033[31m⛔ {reason}\033[0m")
                return reason
        else:
            return "Permission denied: invalid command"

    reason = check_rules(block.name, block.input)

    if reason:
        decision = ask_user(block.name, block.input, reason)
        if decision == UserChoice.DENY:
            return "Permission denied by user"

    return None


def log_hook(block: ToolUseBlock) -> None:
    args_preview = ", ".join(map(str, list(block.input.values())[:2]))[:60]
    print(f"\033[90m[HOOK] {block.name}({args_preview})\033[0m")


def large_output_hook(block: ToolUseBlock, output: str) -> None:
    if len(str(output)) > 100_000:
        print(f"\033[33m[HOOK] ⚠ Large output from {block.name}: {len(str(output))} chars\033[0m")


def context_inject_hook(query: str) -> None:
    print(f"\033[90m[HOOK] UserPromptSubmit: working in {WORKDIR}\033[0m")


def summary_hook(messages: list[dict[str, Any]]) -> None:
    tool_count = sum(
        1
        for msg in messages
        for b in (msg.get("content", []) if isinstance(msg.get("content"), list) else [])
        if getattr(b, "type", None) == "tool_use"
    )
    print(f"\033[90m[HOOK] Stop: session used {tool_count} tool calls\033[0m")


register_hook(HookEvent.USER_PROMPT_SUBMIT, context_inject_hook)
register_hook(HookEvent.PRE_TOOL_USE, permission_hook)
register_hook(HookEvent.PRE_TOOL_USE, log_hook)
register_hook(HookEvent.POST_TOOL_USE, large_output_hook)
register_hook(HookEvent.STOP, summary_hook)
