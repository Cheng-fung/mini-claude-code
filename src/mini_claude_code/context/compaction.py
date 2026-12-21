"""
职责：四层上下文压缩管线（Context Compaction Pipeline）。

按成本由低到高依次压缩，尽量推迟昂贵的 LLM 全量摘要：
- L3 tool_result_budget：超大单条工具输出落盘到 .task_outputs/tool-results/，仅留文件路径与预览
- L1 snip_compact：消息数超限时裁剪中间历史，严格维护 tool_use / tool_result 成对及 user/assistant 交替
- L2 micro_compact：仅保留最近 KEEP_RECENT 条 tool_result 原文，更早结果替换为轻量占位符
- L4 compact_history / reactive_compact：超阈值或触发 prompt too long 时先存 transcript 再由 LLM 摘要
"""

import json
import time
from pathlib import Path
from typing import Any

from mini_claude_code.config import MODEL, TOOL_RESULTS_DIR, TRANSCRIPT_DIR, client

CONTEXT_LIMIT = 50_000  # 触发 L4 自动压缩的估算字符阈值
KEEP_RECENT = 3  # L2 保留最近多少个 tool_result 原文
PERSIST_THRESHOLD = 30_000  # L3 单个工具输出超过此字符数时落盘

COMPACT_TOOL = {
    "name": "compact",
    "description": "Summarize earlier conversation to free context space.",
    "input_schema": {
        "type": "object",
        "properties": {
            "focus": {"type": "string"},  # 可选：指定摘要重点保留什么
        },
    },
}


def estimate_size(messages: list[dict[str, Any]]) -> int:
    """快速低成本估算上下文体积"""
    return len(str(messages))


def _block_type(block: Any) -> str | None:
    return block.get("type", None) if isinstance(block, dict) else getattr(block, "type", None)


def _message_has_tool_use(msg: dict[str, Any]) -> bool:
    if msg.get("role") != "assistant":
        return False

    content = msg.get("content")
    if not isinstance(content, list):
        return False

    for block in content:
        if _block_type(block) == "tool_use":
            return True
    return False


def _is_tool_result_message(msg: dict[str, Any]) -> bool:
    if msg.get("role") != "user":
        return False

    content = msg.get("content")
    if not isinstance(content, list):
        return False

    for block in content:
        if isinstance(block, dict) and _block_type(block) == "tool_result":
            return True
    return False


# L3: toolResultBudget — persist large results to disk
def persist_large_output(tool_use_id: str, output: str) -> str:
    if len(output) <= PERSIST_THRESHOLD:
        return output

    TOOL_RESULTS_DIR.mkdir(parents=True, exist_ok=True)
    path = TOOL_RESULTS_DIR / f"{tool_use_id}.txt"

    if not path.exists():
        path.write_text(output, encoding="utf-8")

    return (
        f"<persisted-output>\nFull output: {path}\nPreview:\n{output[:2000]}\n</persisted-output>"
    )


def tool_result_budget(
    messages: list[dict[str, Any]], max_bytes: int = 200_000
) -> list[dict[str, Any]]:
    last = messages[-1] if messages else None
    if not last or not _is_tool_result_message(last):
        return messages
    blocks = [
        b
        for b in last.get("content", [])
        if isinstance(b, dict) and _block_type(b) == "tool_result"
    ]
    total = sum(len(str(b.get("content", ""))) for b in blocks)
    if total <= max_bytes:
        return messages
    ranked = sorted(blocks, key=lambda p: len(str(p.get("content", ""))), reverse=True)
    for block in ranked:
        if total <= max_bytes:
            break
        content = str(block.get("content", ""))
        if len(content) <= PERSIST_THRESHOLD:
            continue
        tool_use_id = block.get("tool_use_id", "unknown")
        block["content"] = persist_large_output(tool_use_id, content)
        total = sum(len(str(b.get("content", ""))) for b in blocks)
    return messages


# L1: snipCompact — trim middle messages
def _append_user_notice(msg: dict[str, Any], notice: str) -> dict[str, Any]:
    """在不修改原 dict 的前提下，把提示文本追加到一条 user 消息末尾。"""
    content = msg.get("content", "")
    if isinstance(content, list):
        # tool_result 保持在前面，text 块追加在末尾，符合 Anthropic 协议
        return {**msg, "content": [*content, {"type": "text", "text": notice}]}
    return {**msg, "content": f"{content}\n\n{notice}"}


def snip_compact(messages: list[dict[str, Any]], max_messages: int = 50) -> list[dict[str, Any]]:
    """裁剪过长历史中的中间片段，同时保护 tool_use/tool_result 配对不被拦腰切断。"""
    if len(messages) <= max_messages:
        return messages

    keep_head = 3
    keep_tail = max_messages - keep_head
    head_end = keep_head
    tail_start = len(messages) - keep_tail

    if head_end > 0 and _message_has_tool_use(messages[head_end - 1]):
        while head_end < len(messages) and _is_tool_result_message(messages[head_end]):
            head_end += 1

    if (
        0 < tail_start < len(messages)
        and _is_tool_result_message(messages[tail_start])
        and _message_has_tool_use(messages[tail_start - 1])
    ):
        tail_start -= 1

    while tail_start < len(messages) and messages[tail_start].get("role") != "assistant":
        tail_start += 1

    if head_end >= tail_start:
        return messages
    snipped = tail_start - head_end
    print(f"  \033[90m[snip compact] trimmed {snipped} middle messages\033[0m")
    notice = f"[snipped {snipped} messages]"

    # 按左侧最后一条消息的角色决定“合并”还是“插入”，保证左右严格交替
    if messages[head_end - 1].get("role") == "user":
        head = [*messages[: head_end - 1], _append_user_notice(messages[head_end - 1], notice)]
        return head + messages[tail_start:]

    snipped_msg = [{"role": "user", "content": notice}]
    return messages[:head_end] + snipped_msg + messages[tail_start:]


# L2: microCompact — old result placeholders
def collect_tool_results(messages: list[dict[str, Any]]) -> list[dict[str, Any]]:
    blocks = []
    for m in messages:
        if m.get("role") != "user" or not isinstance(m.get("content"), list):
            continue
        for block in m.get("content", []):
            if not isinstance(block, dict) or block.get("type") != "tool_result":
                continue
            blocks.append(block)

    return blocks


def micro_compact(messages: list[dict[str, Any]]) -> list[dict[str, Any]]:
    tool_results = collect_tool_results(messages)
    if len(tool_results) <= KEEP_RECENT:
        return messages
    for b in tool_results[:-KEEP_RECENT]:
        if len(str(b.get("content", ""))) > 120:
            b["content"] = "[Earlier tool result compacted. Re-run if needed.]"
    return messages


# L4: autoCompact — LLM full summary
def write_transcript(messages: list[dict[str, Any]]) -> Path:
    TRANSCRIPT_DIR.mkdir(parents=True, exist_ok=True)
    path = TRANSCRIPT_DIR / f"transcript_{int(time.time_ns())}.jsonl"
    with open(path, "w", encoding="utf-8") as f:
        f.writelines(json.dumps(m, default=str, ensure_ascii=False) + "\n" for m in messages)
    return path


def summarize_history(messages: list[dict[str, Any]], focus: str | None = None) -> str:
    conversation = json.dumps(messages, default=str, ensure_ascii=False)[:80000]
    focus_hint = f"\nPay special attention to: {focus}\n" if focus else ""
    prompt = (
        "Summarize this coding-agent conversation so work can continue.\n"
        "Preserve: 1. current goal, 2. key findings/decisions, 3. files read/changed, "
        "4. remaining work, 5. user constraints.\nBe compact but concrete.\n"
        f"{focus_hint}\n" + conversation
    )
    response = client.messages.create(
        model=MODEL, messages=[{"role": "user", "content": prompt}], max_tokens=2000
    )
    return (
        "\n".join(
            getattr(b, "text", "") for b in response.content if getattr(b, "type", None) == "text"
        ).strip()
        or "(empty summary)"
    )


def compact_history(
    messages: list[dict[str, Any]], focus: str | None = None
) -> list[dict[str, Any]]:
    transcript_path = write_transcript(messages)
    print(f"[transcript saved: {transcript_path}]")
    summary = summarize_history(messages, focus)
    return [
        {
            "role": "user",
            "content": (
                f"[Compacted]\n\n{summary}\n\n"
                "[Conversation history has already been compacted. "
                "Do not call compact again; continue assisting the user.]"
            ),
        }
    ]


def reactive_compact(messages: list[dict[str, Any]]) -> list[dict[str, Any]]:
    write_transcript(messages)
    summary = summarize_history(messages)
    tail_start = max(0, len(messages) - 5)
    if (
        0 < tail_start < len(messages)
        and _is_tool_result_message(messages[tail_start])
        and _message_has_tool_use(messages[tail_start - 1])
    ):
        tail_start -= 1

    while tail_start < len(messages) and messages[tail_start].get("role") != "assistant":
        tail_start += 1

    return [
        {"role": "user", "content": f"[Reactive Compacted]\n\n{summary}"},
        *messages[tail_start:],
    ]


def prepare_context(messages: list[dict[str, Any]]) -> None:
    """每次模型调用前的标准压缩入口：依次执行 L3 → L1 → L2，超阈值时再触发 L4 全量摘要。"""
    messages[:] = tool_result_budget(messages)  # L3
    messages[:] = snip_compact(messages)  # L1
    messages[:] = micro_compact(messages)  # L2

    if estimate_size(messages) > CONTEXT_LIMIT:
        print("[auto compact]")
        messages[:] = compact_history(messages)  # L4
