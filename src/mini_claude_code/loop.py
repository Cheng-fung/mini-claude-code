"""
职责：核心 Agent 主循环（ReAct Loop）。

编排每一轮的完整生命周期：
1. 注入外部异步事件（Cron 定时任务、Teammate 收件箱、后台命令通知）
2. 检索相关跨会话记忆并在请求副本中临时注入（不污染持久历史）
3. 执行四层上下文压缩，流式调用模型并走三路径错误恢复（重试 / 降级 / 响应式压缩 / max_tokens 升级）
4. 按 PreToolUse Hook → 后台分派或同步执行 → PostToolUse Hook 顺序调度工具，每轮刷新动态工具池与系统提示词
"""

from typing import Any, Callable, cast

from anthropic.types import Message, ToolUseBlock

from mini_claude_code.config import client
from mini_claude_code.context import (
    COMPACT_TOOL,
    compact_history,
    consolidate_memories,
    extract_memories,
    load_memories,
    prepare_context,
    reactive_compact,
)
from mini_claude_code.prompt import PromptContext, build_context, get_system_prompt
from mini_claude_code.recovery import (
    CONTINUATION_PROMPT,
    DEFAULT_MAX_TOKENS,
    ESCALATED_MAX_TOKENS,
    MAX_RECOVERY_RETRIES,
    RecoveryState,
    is_prompt_too_long_error,
    with_retry,
)
from mini_claude_code.safety import HookEvent, trigger_hooks
from mini_claude_code.tasks import (
    CronJob,
    collect_background_results,
    consume_cron_queue,
    should_run_background,
    start_background_task,
)
from mini_claude_code.team import consume_lead_inbox, list_active_teammates
from mini_claude_code.tools.registry import TODO_TOOL, assemble_tool_pool


def _execute_tool(block: ToolUseBlock, handlers: dict[str, Callable[..., str]]) -> str:
    handler = handlers.get(block.name)
    try:
        output = handler(**block.input) if handler else f"Unknown: {block.name}"
    except Exception as e:  # noqa: BLE001
        output = f"Error: {e}"
    return output


def _inject_cron_jobs(messages: list[dict[str, Any]], jobs: list[CronJob]) -> None:
    if not jobs:
        return

    for job in jobs:
        print(f"  \033[35m[inject cron] {job.prompt[:50]}\033[0m")
    combined = "\n\n".join(f"[Scheduled] {job.prompt}" for job in jobs)

    if messages and messages[-1]["role"] == "user":
        content = messages[-1]["content"]
        if isinstance(content, str):
            messages[-1]["content"] += "\n\n" + combined
        elif isinstance(content, list):
            content.append({"type": "text", "text": combined})
    else:
        messages.append({"role": "user", "content": combined})


def _inject_notifications_to_last_user(messages: list[dict[str, Any]]) -> None:
    if not messages or messages[-1]["role"] != "user":
        return
    notifications = collect_background_results()
    if not notifications:
        return
    content = messages[-1]["content"]

    if isinstance(content, str):
        messages[-1]["content"] += "\n\n" + "\n\n".join(notifications)
    elif isinstance(content, list):
        for notif in notifications:
            content.append({"type": "text", "text": notif})
    print(f"  \033[32m[inject] {len(notifications)} background notification(s)\033[0m")


def _inject_inbox_messages(messages: list[dict[str, Any]], inbox: list[dict[str, Any]]) -> None:
    lines = []
    for m in inbox:
        req_id = m.get("metadata", {}).get("request_id", "")
        msg_type = m.get("type", "message")
        tag = f"[{msg_type} req:{req_id}]" if req_id else f"[{msg_type}]"
        lines.append(f"From {m['from']} {tag}: {m['content']}")
    inbox_text = "[Inbox]\n" + "\n".join(lines)
    if messages and messages[-1]["role"] == "user":
        content = messages[-1]["content"]
        if isinstance(content, str):
            messages[-1]["content"] += "\n\n" + inbox_text
        elif isinstance(content, list):
            content.append({"type": "text", "text": inbox_text})
    else:
        messages.append({"role": "user", "content": inbox_text})
    print(f"  \033[33m[inbox] injected {len(inbox)} message(s)\033[0m")


def _call_model_stream(
        state: RecoveryState,
        system: str,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]],
        max_tokens: int,
        on_text: Callable[[str], None] | None = None,
) -> Message:
    """流式调用模型：实时推送文本增量，流结束或异常中断时在 finally 中补齐换行。"""
    with client.messages.stream(
            model=state.current_model,
            system=system,
            messages=messages,
            tools=tools,
            max_tokens=max_tokens,
    ) as stream:
        streamed_any = False
        try:
            if on_text is not None:
                for text in stream.text_stream:
                    on_text(text)
                    streamed_any = True
            return stream.get_final_message()
        finally:
            if streamed_any and on_text is not None:
                on_text("\n")


def update_context() -> PromptContext:
    """聚合当前工具池与活跃队友列表，生成用于组装系统提示词的上下文快照。"""
    tools, _ = assemble_tool_pool()
    enabled_tools = [t["name"] for t in tools]
    return build_context(enabled_tools, list_active_teammates())


def agent_loop(
        messages: list[dict[str, Any]],
        context: PromptContext,
        on_text: Callable[[str], None] | None = None,
) -> None:
    state = RecoveryState()
    max_tokens = DEFAULT_MAX_TOKENS

    rounds_since_todo = 0

    fired = consume_cron_queue()
    if fired:
        _inject_cron_jobs(messages, fired)

    inbox = consume_lead_inbox(route_protocol=True)
    if inbox:
        _inject_inbox_messages(messages, inbox)

    if not messages:
        return

    _inject_notifications_to_last_user(messages)

    # 只在“发给模型的请求副本”里临时前置相关记忆，避免记忆文本随对话累积重复落入历史
    memories_content = load_memories(messages)
    memory_msg = (
        messages[-1]
        if messages
           and messages[-1].get("role") == "user"
           and isinstance(messages[-1].get("content"), str)
        else None
    )
    system = get_system_prompt(context)

    while True:
        tools, handlers = assemble_tool_pool()

        fired = consume_cron_queue()
        if fired:
            _inject_cron_jobs(messages, fired)

        inbox = consume_lead_inbox(route_protocol=True)
        if inbox:
            _inject_inbox_messages(messages, inbox)

        pre_compress = messages.copy()
        prepare_context(messages)
        try:
            request_messages = messages
            if memories_content and memory_msg is not None:
                memory_idx = next(
                    (i for i in range(len(messages) - 1, -1, -1) if messages[i] is memory_msg), None
                )
                if memory_idx is not None:
                    request_messages = messages.copy()
                    request_messages[memory_idx] = {
                        **memory_msg,
                        "content": f"{memories_content}\n\n{memory_msg.get('content', '')}",
                    }

            response = with_retry(
                lambda: _call_model_stream(
                    state=state,
                    system=system,
                    messages=request_messages,
                    tools=tools,
                    max_tokens=max_tokens,
                    on_text=on_text,
                ),
                state=state,
            )
        except Exception as e:  # noqa: BLE001
            if is_prompt_too_long_error(e):
                if not state.has_attempted_reactive_compact:
                    print("[reactive compact]")
                    messages[:] = reactive_compact(messages)
                    state.has_attempted_reactive_compact = True
                    continue
                print("  \033[31m[unrecoverable] still too long after compact\033[0m")
                messages.append(
                    {
                        "role": "assistant",
                        "content": [
                            {
                                "type": "text",
                                "text": "[Error] Context too large, cannot continue.",
                            }
                        ],
                    }
                )
                return

            name = type(e).__name__
            print(f"[unrecoverable] {name}: {str(e)[:100]}")
            messages.append(
                {
                    "role": "assistant",
                    "content": [{"type": "text", "text": f"[Error] {name}: {str(e)[:200]}"}],
                }
            )
            return

        if response.stop_reason == "max_tokens":
            if not state.has_escalated:
                max_tokens = ESCALATED_MAX_TOKENS
                state.has_escalated = True
                print(
                    f"  \033[33m[max_tokens] escalating"
                    f" {DEFAULT_MAX_TOKENS} -> {ESCALATED_MAX_TOKENS}\033[0m"
                )
                continue
            messages.append({"role": "assistant", "content": response.content})

            if state.recovery_count < MAX_RECOVERY_RETRIES:
                messages.append({"role": "user", "content": CONTINUATION_PROMPT})
                state.recovery_count += 1
                print(
                    f"  \033[33m[max_tokens] continuation"
                    f" {state.recovery_count}/{MAX_RECOVERY_RETRIES}\033[0m"
                )
                continue
            print("  \033[31m[max_tokens] recovery limit reached\033[0m")
            return

        # 模型请求继续或完成单轮后，复位 max_tokens 升级状态，避免后续普通轮次长期占用高上限
        max_tokens = DEFAULT_MAX_TOKENS
        state.has_escalated = False

        ai_msg = {"role": "assistant", "content": response.content}
        messages.append(ai_msg)

        tool_calls: list[ToolUseBlock] = [
            block for block in response.content if block.type == "tool_use"
        ]

        if not tool_calls:
            force = trigger_hooks(HookEvent.STOP, messages)
            if force:
                messages.append({"role": "user", "content": force})
                continue
            extract_memories(pre_compress + [ai_msg])
            consolidate_memories()
            return

        results = []
        used_todo = False
        compacted_now = False
        for block in tool_calls:
            print(f"\033[33m> {block.name}\033[0m")

            # compact 会就地重写 messages，必须中断当前工具批并立即刷新系统提示词后进入下一轮
            if block.name == COMPACT_TOOL["name"]:
                focus = block.input.get("focus", None)
                messages[:] = compact_history(
                    messages[:-1], focus=focus if isinstance(focus, str) else None
                )
                compacted_now = True
                break

            blocked = trigger_hooks(HookEvent.PRE_TOOL_USE, block)
            if blocked:
                results.append(
                    {"type": "tool_result", "tool_use_id": block.id, "content": str(blocked)}
                )
                continue

            if should_run_background(block.name, block.input):
                cmd = block.input.get("command", block.name)

                def _create_runner(b, h: dict[str, Callable[..., str]]):
                    return lambda: _execute_tool(b, h)

                bg_id = start_background_task(
                    block.id, cast(str, cmd), _create_runner(block, handlers)
                )
                output = (
                    f"[Background task {bg_id} started] Command: {cmd}. "
                    "Result will be available when complete."
                )
            else:
                output = _execute_tool(block, handlers)
                print(str(output)[:300])

            results.append({"type": "tool_result", "tool_use_id": block.id, "content": output})
            trigger_hooks(HookEvent.POST_TOOL_USE, block, output)
            # 连续 3 轮工具调用未更新 todo 时，向模型追加轻量催促提醒
            if not used_todo and block.name == TODO_TOOL["name"]:
                used_todo = True

        if compacted_now:
            system = get_system_prompt(update_context())
            continue

        rounds_since_todo = 0 if used_todo else rounds_since_todo + 1

        if rounds_since_todo >= 3:
            results.append({"type": "text", "text": "<reminder>Update your todos.</reminder>"})
            rounds_since_todo = 0

        bg_notifications = collect_background_results()
        if bg_notifications:
            for notif in bg_notifications:
                results.append({"type": "text", "text": notif})
            print(f"  \033[32m[inject] {len(bg_notifications)} background notification(s)\033[0m")
        messages.append({"role": "user", "content": results})
        system = get_system_prompt(update_context())
