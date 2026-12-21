"""
职责：多 Agent 请求-响应协议状态机（关机审批 shutdown / 计划审批 plan_approval）。

通过唯一 request_id 关联异步请求与响应，维护 PENDING → APPROVED/REJECTED 状态流转，
并在 Lead 消费收件箱时自动路由协议响应消息；内置 TTL 与上限淘汰防止长时间运行内存增长。
"""

import random
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from enum import StrEnum
from typing import Any, TypedDict

from mini_claude_code.team.bus import BUS


class ProtocolStatus(StrEnum):
    PENDING = "pending"
    APPROVED = "approved"
    REJECTED = "rejected"


@dataclass
class ProtocolState:
    request_id: str
    type: str
    sender: str
    target: str
    status: ProtocolStatus = ProtocolStatus.PENDING
    payload: str = ""
    created_at: float = field(default_factory=time.time)


pending_requests: dict[str, ProtocolState] = {}
_protocol_lock = threading.Lock()

REQUEST_TTL_SECONDS = 3600  # 超过 1 小时的旧记录清理
MAX_TRACKED_REQUESTS = 500  # 兜底最大保留条数


def _prune_requests_locked() -> None:
    """调用前必须已持有 _protocol_lock：清理过期与超量记录。"""
    now = time.time()
    expired = [
        req_id
        for req_id, state in pending_requests.items()
        if now - state.created_at > REQUEST_TTL_SECONDS
    ]
    for req_id in expired:
        pending_requests.pop(req_id, None)

    # 若仍超过上限，按插入顺序优先淘汰最老的已完成记录，再淘汰最老记录
    while len(pending_requests) > MAX_TRACKED_REQUESTS:
        finished_id = next(
            (k for k, v in pending_requests.items() if v.status != ProtocolStatus.PENDING),
            None,
        )
        pending_requests.pop(finished_id or next(iter(pending_requests)), None)


def new_request_id() -> str:
    return f"req_{random.randint(0, 999999):06d}"


def match_response(response_type: str, request_id: str, approve: bool):
    with _protocol_lock:
        state = pending_requests.get(request_id)
        if not state:
            print(f"  \033[31m[protocol] unknown request_id: {request_id}\033[0m")
            return
        if (state.type == "shutdown" and response_type != "shutdown_response") or (
                state.type == "plan_approval" and response_type != "plan_approval_response"
        ):
            print(
                f"  \033[31m[protocol] type mismatch ({request_id}): expected {state.type}_response, got {response_type}\033[0m"
            )
            return
        if state.status != ProtocolStatus.PENDING:
            print(
                f"  \033[33m[protocol] {request_id} already {state.status}, ignoring duplicate\033[0m"
            )
            return
        state.status = ProtocolStatus.APPROVED if approve else ProtocolStatus.REJECTED
        req_type = state.type
        new_status = state.status
    icon = "✓" if approve else "✗"
    color = "32" if approve else "31"
    print(f"  \033[{color}m[protocol] {req_type} {icon} ({request_id}: {new_status})\033[0m")


def consume_lead_inbox(route_protocol: bool = True) -> list[dict[str, Any]]:
    msgs = BUS.read_inbox("lead")
    if route_protocol:
        for msg in msgs:
            meta = msg.get("metadata", {})
            req_id = meta.get("request_id", "")
            msg_type = msg.get("type", "")
            if req_id and msg_type.endswith("_response"):
                match_response(msg_type, req_id, bool(meta.get("approve", False)))

    return msgs


def submit_plan(from_name: str, plan: str) -> tuple[str, str]:
    with _protocol_lock:
        _prune_requests_locked()
        req_id = new_request_id()
        pending_requests[req_id] = ProtocolState(
            request_id=req_id,
            type="plan_approval",
            sender=from_name,
            target="lead",
            payload=plan,
        )

    BUS.send(
        from_agent=from_name,
        to_agent="lead",
        msg_type="plan_approval_request",
        content=plan,
        metadata={"request_id": req_id},
    )

    return req_id, f"Plan submitted ({req_id}). Waiting for approval..."


def run_submit_plan(from_name: str, plan: str) -> str:
    _, output = submit_plan(from_name, plan)
    return output


def run_request_shutdown(teammate: str) -> str:
    with _protocol_lock:
        _prune_requests_locked()
        req_id = new_request_id()
        pending_requests[req_id] = ProtocolState(
            request_id=req_id, type="shutdown", sender="lead", target=teammate
        )
    BUS.send(
        from_agent="lead",
        to_agent=teammate,
        content="Please shut down gracefully.",
        msg_type="shutdown_request",
        metadata={"request_id": req_id},
    )
    print(f"  \033[35m[protocol] shutdown_request → {teammate} ({req_id})\033[0m")
    return f"Shutdown request sent to {teammate} (req: {req_id})"


def run_request_plan(teammate: str, task: str) -> str:
    BUS.send(from_agent="lead", to_agent=teammate, content=f"Please submit a plan for: {task}")
    return f"Asked {teammate} to submit a plan"


def run_review_plan(request_id: str, approve: bool, feedback: str = "") -> str:
    with _protocol_lock:
        state = pending_requests.get(request_id)
        if not state:
            return f"Request {request_id} not found"
        if state.type != "plan_approval":
            return f"Request {request_id} is not a plan_approval request (got {state.type})"
        if state.status != ProtocolStatus.PENDING:
            return f"Request {request_id} already {state.status}"
        state.status = ProtocolStatus.APPROVED if approve else ProtocolStatus.REJECTED
        target = state.sender
    BUS.send(
        from_agent="lead",
        to_agent=target,
        content=feedback or ("Approved" if approve else "Rejected"),
        msg_type="plan_approval_response",
        metadata={"request_id": request_id, "approve": approve},
    )
    print(
        f"  \033[{'32' if approve else '31'}m[protocol] plan {'✓' if approve else '✗'} ({request_id})\033[0m"
    )
    return f"Plan {'approved' if approve else 'rejected'} ({request_id})"


class TeamTool(TypedDict):
    name: str
    description: str
    input_schema: dict[str, Any]


SUBMIT_PLAN_TOOL: TeamTool = {
    "name": "submit_plan",
    "description": "Submit a plan for Lead approval.",
    "input_schema": {
        "type": "object",
        "properties": {
            "plan": {"type": "string"},
        },
        "required": ["plan"],
    },
}

REQUEST_SHUTDOWN_TOOL: TeamTool = {
    "name": "request_shutdown",
    "description": "Request a teammate to shut down gracefully.",
    "input_schema": {
        "type": "object",
        "properties": {
            "teammate": {"type": "string"},
        },
        "required": ["teammate"],
    },
}

REQUEST_PLAN_TOOL: TeamTool = {
    "name": "request_plan",
    "description": "Ask a teammate to submit a plan for review.",
    "input_schema": {
        "type": "object",
        "properties": {
            "teammate": {"type": "string"},
            "task": {"type": "string"},
        },
        "required": ["teammate", "task"],
    },
}

REVIEW_PLAN_TOOL: TeamTool = {
    "name": "review_plan",
    "description": "Approve or reject a submitted plan by request_id.",
    "input_schema": {
        "type": "object",
        "properties": {
            "request_id": {"type": "string"},
            "approve": {"type": "boolean"},
            "feedback": {"type": "string"},
        },
        "required": ["request_id", "approve"],
    },
}

PROTOCOL_TOOLS = [
    REQUEST_SHUTDOWN_TOOL,
    REQUEST_PLAN_TOOL,
    REVIEW_PLAN_TOOL,
]

PROTOCOL_TOOL_HANDLERS: dict[str, Callable[..., str]] = {
    REQUEST_SHUTDOWN_TOOL["name"]: run_request_shutdown,
    REQUEST_PLAN_TOOL["name"]: run_request_plan,
    REVIEW_PLAN_TOOL["name"]: run_review_plan,
}
