"""
职责：后台自主 Teammate 执行线程（WORK → IDLE → SHUTDOWN 生命周期）。

核心机制：
- 独立线程运行自己的 Agent 循环，支持收件箱消息、计划审批阻塞门控（waiting_plan）、任务板空闲自领
- 认领绑定了 worktree 的任务后，线程局部 wt_ctx 自动把 bash/文件工具重定向到隔离的 Git Worktree 目录
- 空闲超时或收到 Lead 的 shutdown_request 时优雅退出，并在 finally 中兜底回报最终结果
"""

import json
import threading
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any, Literal, TypedDict

from anthropic.types import ToolUseBlock

from mini_claude_code.config import MAX_TOKENS, MODEL, WORKTREES_DIR, client
from mini_claude_code.prompt import PROMPT_SECTIONS
from mini_claude_code.tasks import (
    CLAIM_TASK_TOOL,
    COMPLETE_TASK_TOOL,
    LIST_TASKS_TOOL,
    claim_task,
    load_task,
    run_claim_task,
    run_complete_task,
    run_list_tasks,
    scan_unclaimed_tasks,
)
from mini_claude_code.team.bus import BUS
from mini_claude_code.team.protocols import SUBMIT_PLAN_TOOL, consume_lead_inbox, submit_plan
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

active_teammates: dict[str, bool] = {}
_team_lock = threading.Lock()
IDLE_POLL_INTERVAL = 5
IDLE_TIMEOUT = 60
MAX_WORK_ROUNDS = 25


class TeamTool(TypedDict):
    name: str
    description: str
    input_schema: dict[str, Any]


SEND_MESSAGE_TOOL: TeamTool = {
    "name": "send_message",
    "description": "Send message to a teammate via MessageBus.",
    "input_schema": {
        "type": "object",
        "properties": {"to": {"type": "string"}, "content": {"type": "string"}},
        "required": ["to", "content"],
    },
}

_SUB_TOOLS = [
    BASH_TOOL,
    WRITE_TOOL,
    READ_TOOL,
    EDIT_TOOL,
    GLOB_TOOL,
    SEND_MESSAGE_TOOL,
    SUBMIT_PLAN_TOOL,
    LIST_TASKS_TOOL,
    CLAIM_TASK_TOOL,
    COMPLETE_TASK_TOOL,
]
_SUB_HANDLERS: dict[str, Callable[..., str]] = {
    LIST_TASKS_TOOL["name"]: run_list_tasks,
}

SPAWN_TEAMMATE_TOOL: TeamTool = {
    "name": "spawn_teammate",
    "description": "Spawn a teammate agent in a background thread.",
    "input_schema": {
        "type": "object",
        "properties": {
            "name": {"type": "string"},
            "role": {"type": "string"},
            "prompt": {"type": "string"},
        },
        "required": ["name", "role", "prompt"],
    },
}

CHECK_INBOX_TOOL: TeamTool = {
    "name": "check_inbox",
    "description": "Check Lead's inbox. Routes protocol responses automatically.",
    "input_schema": {"type": "object", "properties": {}, "required": []},
}


def _inject_text(messages: list[dict[str, Any]], text: str) -> None:
    if messages and messages[-1]["role"] == "user":
        content = messages[-1]["content"]
        if isinstance(content, str):
            messages[-1]["content"] += "\n\n" + text
        elif isinstance(content, list):
            content.append({"type": "text", "text": text})
    else:
        messages.append({"role": "user", "content": text})


def _process_teammate_inbox(
        name: str,
        inbox: list[dict[str, Any]],
        messages: list[dict[str, Any]],
        protocol_ctx: dict[str, str | None] | None = None
) -> tuple[bool, bool]:
    non_protocol = []
    has_new_input = False
    for msg in inbox:
        meta = msg.get("metadata", {})
        if msg.get("type") == "shutdown_request":
            req_id = meta.get("request_id")
            BUS.send(
                from_agent=name,
                to_agent="lead",
                msg_type="shutdown_response",
                content="Shutting down gracefully.",
                metadata={"request_id": req_id, "approve": True},
            )
            print(f"  \033[35m[protocol] {name} approved shutdown ({req_id})\033[0m")
            return True, False
        elif msg.get("type") == "plan_approval_response":
            req_id = meta.get("request_id")
            if protocol_ctx is not None:
                waiting = protocol_ctx.get("waiting_plan")
                if waiting is not None and (not req_id or req_id == waiting):
                    protocol_ctx["waiting_plan"] = None
            approve = meta.get("approve", False)
            _inject_text(
                messages,
                "[Plan approved] Proceed with the task."
                if approve
                else f"[Plan rejected] Feedback: {msg['content']}",
            )
            has_new_input = True
        else:
            non_protocol.append(msg)

    if non_protocol:
        _inject_text(messages, f"<inbox>{json.dumps(non_protocol, ensure_ascii=False)}</inbox>")
        has_new_input = True
    return False, has_new_input


def _ensure_identity(messages: list[dict[str, Any]], name: str, role: str) -> None:
    if len(messages) > 3:
        return
    identity_text = f"<identity>You are '{name}', role: {role}. Continue your work.</identity>"
    if messages and messages[0]["role"] == "user" and isinstance(messages[0]["content"], str):
        content = messages[0]["content"]
        if "<identity>" in content:
            return
        messages[0]["content"] = identity_text + "\n\n" + content
    else:
        messages.insert(0, {"role": "user", "content": identity_text})


def _wait_for_plan_approval(name: str, messages: list[dict[str, Any]], protocol_ctx: dict[str, str | None]) -> bool:
    """真正阻塞等待 Lead 审批计划（不消耗工作轮次）；等待期间若收到关机指令则立即返回 True。"""
    while protocol_ctx["waiting_plan"]:
        time.sleep(IDLE_POLL_INTERVAL)
        inbox = BUS.read_inbox(name)
        if not inbox:
            continue
        should_stop, _ = _process_teammate_inbox(
            name=name, inbox=inbox, messages=messages, protocol_ctx=protocol_ctx
        )
        if should_stop:
            return True
    return False


def list_active_teammates() -> list[str]:
    with _team_lock:
        return sorted(active_teammates.keys())


def idle_poll(
        name: str, messages: list[dict[str, Any]], wt_ctx: dict[str, Path | None],
        protocol_ctx: dict[str, str | None] | None = None
) -> Literal["work", "shutdown", "timeout"]:
    for _ in range(max(1, int(IDLE_TIMEOUT // IDLE_POLL_INTERVAL))):
        time.sleep(IDLE_POLL_INTERVAL)
        inbox = BUS.read_inbox(name)
        if inbox:
            should_stop, has_new_input = _process_teammate_inbox(
                name=name, inbox=inbox, messages=messages, protocol_ctx=protocol_ctx
            )
            if should_stop:
                return "shutdown"
            if has_new_input:
                print(f"  \033[36m[idle] {name} found inbox messages\033[0m")
                return "work"

        unclaimed = scan_unclaimed_tasks()
        if unclaimed:
            task = unclaimed[0]
            result = claim_task(task.id, owner=name)
            if "Claimed" in result:
                if task.worktree:
                    wt_path = WORKTREES_DIR / task.worktree
                    wt_ctx["path"] = wt_path
                else:
                    wt_ctx["path"] = None
                _inject_text(
                    messages,
                    (
                        f"<auto-claimed>Task {task.id}: {task.subject}\n{task.description}</auto-claimed>"
                        f"{f'\n{wt_ctx["path"]}' if wt_ctx['path'] else ''}"
                    ),
                )
                print(f"  \033[32m[idle] {name} auto-claimed: {task.subject}\033[0m")
                return "work"

            print(f"  \033[33m[idle] {name} claim failed: {result}\033[0m")

    print(f"  \033[31m[idle] {name} timeout ({IDLE_TIMEOUT}s)\033[0m")
    return "timeout"


def spawn_teammate_thread(name: str, role: str, prompt: str) -> str:
    with _team_lock:
        if name in active_teammates:
            return f"Teammate: {name} already exists."
        active_teammates[name] = True

    BUS.clear_inbox(name)

    system = "\n".join(
        [
            f"You are '{name}', a {role}.",
            f"{PROMPT_SECTIONS['environment']}",
            f"{PROMPT_SECTIONS['workspace']}",
            "Use tools to complete tasks. Send results via send_message to 'lead'. ",
            "Use submit_plan when asked to submit a plan for approval. ",
            "You can list, claim, and complete tasks on the shared task board. ",
            "If a task has a worktree, your bash/read_file/write_file tools automatically run inside that worktree directory. ",
            "After finishing a claimed task, ALWAYS call complete_task(task_id) and send_message to 'lead' before stopping.",
        ]
    )

    def run():
        wt_ctx: dict[str, Path | None] = {"path": None}
        protocol_ctx: dict[str, str | None] = {"waiting_plan": None}
        messages: list[dict[str, Any]] = [{"role": "user", "content": prompt}]
        reported_to_lead = False

        def _run_bash(command: str, run_in_background: bool = False) -> str:
            return run_bash(command, run_in_background=run_in_background, cwd=wt_ctx["path"])

        def _run_read(path: str, limit: int | None = None, offset: int = 0) -> str:
            return run_read(path, limit=limit, offset=offset, cwd=wt_ctx["path"])

        def _run_write(path: str, content: str) -> str:
            return run_write(path, content, cwd=wt_ctx["path"])

        def _run_edit(path: str, old_text: str, new_text: str) -> str:
            return run_edit(path, old_text, new_text, cwd=wt_ctx["path"])

        def _run_glob(pattern: str) -> str:
            return run_glob(pattern, cwd=wt_ctx["path"])

        def _run_send_message(to: str, content: str) -> str:
            nonlocal reported_to_lead
            BUS.send(name, to, content)
            if to == "lead":
                reported_to_lead = True
            return "Sent"

        def _run_submit_plan(plan: str):
            req_id, result = submit_plan(name, plan)
            protocol_ctx["waiting_plan"] = req_id
            return result

        def _run_claim_task(task_id: str):
            result = run_claim_task(task_id, owner=name)
            if "Claimed" in result:
                task = load_task(task_id)
                wt_ctx["path"] = (WORKTREES_DIR / task.worktree) if task.worktree else None
            return result

        def _run_complete_task(task_id: str):
            result = run_complete_task(task_id)
            if "Completed" in result:
                wt_ctx["path"] = None
            return result

        sub_handlers = {
            **_SUB_HANDLERS,
            BASH_TOOL["name"]: _run_bash,
            READ_TOOL["name"]: _run_read,
            WRITE_TOOL["name"]: _run_write,
            EDIT_TOOL["name"]: _run_edit,
            GLOB_TOOL["name"]: _run_glob,
            SEND_MESSAGE_TOOL["name"]: _run_send_message,
            SUBMIT_PLAN_TOOL["name"]: _run_submit_plan,
            CLAIM_TASK_TOOL["name"]: _run_claim_task,
            COMPLETE_TASK_TOOL["name"]: _run_complete_task,
        }

        try:
            while True:
                _ensure_identity(messages, name, role)
                should_shutdown = False
                for _ in range(MAX_WORK_ROUNDS):
                    inbox = BUS.read_inbox(name)
                    if inbox:
                        should_stop, _ = _process_teammate_inbox(
                            name=name, inbox=inbox, messages=messages, protocol_ctx=protocol_ctx
                        )
                        if should_stop:
                            should_shutdown = True
                            break

                    try:
                        response = client.messages.create(
                            model=MODEL,
                            system=system,
                            messages=messages,
                            tools=_SUB_TOOLS,
                            max_tokens=MAX_TOKENS,
                        )
                    except Exception as e:  # noqa: BLE001
                        print(f"  \033[31m[teammate] {name} error: {e}\033[0m")
                        should_shutdown = True
                        break
                    messages.append({"role": "assistant", "content": response.content})
                    tool_calls: list[ToolUseBlock] = [
                        block for block in response.content if block.type == "tool_use"
                    ]
                    if not tool_calls:
                        break

                    results = []
                    for block in tool_calls:
                        # 同轮若前序 tool_use 已触发计划审批门控，跳过执行后续工具但必须补齐配对 tool_result
                        if protocol_ctx["waiting_plan"]:
                            results.append({
                                "type": "tool_result",
                                "tool_use_id": block.id,
                                "content": (
                                    "Blocked: waiting for Lead approval on plan "
                                    f"{protocol_ctx['waiting_plan']}."
                                ),
                            })
                            continue

                        handler = sub_handlers.get(block.name)
                        try:
                            output = handler(**block.input) if handler else f"Unknown: {block.name}"
                        except Exception as e:  # noqa: BLE001
                            output = f"Error: {e}"
                        results.append(
                            {"type": "tool_result", "tool_use_id": block.id, "content": str(output)}
                        )

                    messages.append({"role": "user", "content": results})

                    if protocol_ctx["waiting_plan"]:
                        if _wait_for_plan_approval(name, messages, protocol_ctx):
                            should_shutdown = True
                            break

                if should_shutdown:
                    break

                idle_result = idle_poll(name=name, messages=messages, wt_ctx=wt_ctx, protocol_ctx=protocol_ctx)
                if idle_result in ("shutdown", "timeout"):
                    break
                reported_to_lead = False
        finally:
            if not reported_to_lead:
                summary = "Done."
                for msg in reversed(messages):
                    if msg["role"] == "assistant" and isinstance(msg["content"], list):
                        for b in msg["content"]:
                            if getattr(b, "type", None) == "text":
                                summary = b.text
                                break
                        else:
                            continue
                        break
                BUS.send(from_agent=name, to_agent="lead", content=summary, msg_type="result")
            with _team_lock:
                active_teammates.pop(name, None)
            print(f"  \033[32m[teammate] {name} finished\033[0m")

    threading.Thread(target=run, daemon=True).start()
    print(f"  \033[36m[teammate] {name} spawned as {role}\033[0m")
    return f"Teammate '{name}' spawned as {role} (autonomous)"


def run_spawn_teammate(name: str, role: str, prompt: str) -> str:
    return spawn_teammate_thread(name, role, prompt)


def run_send_message(to: str, content: str) -> str:
    BUS.send("lead", to, content)
    return f"Sent to {to}"


def run_check_inbox() -> str:
    msgs = consume_lead_inbox(route_protocol=True)
    if not msgs:
        return "(inbox empty)"
    lines = []
    for m in msgs:
        meta = m.get("metadata", {})
        req_id = meta.get("request_id", "")
        tag = f" [{m['type']} req:{req_id}]" if req_id else f" [{m['type']}]"
        lines.append(f"  [{m['from']}]{tag} {m['content'][:200]}")
    return "\n".join(lines)


TEAM_TOOLS = [SPAWN_TEAMMATE_TOOL, SEND_MESSAGE_TOOL, CHECK_INBOX_TOOL]
TEAM_TOOL_HANDLERS: dict[str, Callable[..., str]] = {
    SPAWN_TEAMMATE_TOOL["name"]: run_spawn_teammate,
    SEND_MESSAGE_TOOL["name"]: run_send_message,
    CHECK_INBOX_TOOL["name"]: run_check_inbox,
}
