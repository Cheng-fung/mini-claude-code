import json
import threading
import time
from collections.abc import Callable
from typing import Any, TypedDict

from anthropic.types import ToolUseBlock

from mini_claude_code.config import MAX_TOKENS, MODEL, client
from mini_claude_code.prompt import PROMPT_SECTIONS
from mini_claude_code.team.bus import BUS
from mini_claude_code.team.protocols import SUBMIT_PLAN_TOOL, consume_lead_inbox, submit_plan
from mini_claude_code.tools import BASH_TOOL, READ_TOOL, WRITE_TOOL, run_bash, run_read, run_write

active_teammates: dict[str, bool] = {}
_team_lock = threading.Lock()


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
    name: str, inbox: list[dict[str, Any]], messages: list[dict[str, Any]]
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

_SUB_TOOLS = [BASH_TOOL, WRITE_TOOL, READ_TOOL, SEND_MESSAGE_TOOL, SUBMIT_PLAN_TOOL]
_SUB_HANDLERS: dict[str, Callable[..., str]] = {
    BASH_TOOL["name"]: run_bash,
    READ_TOOL["name"]: run_read,
    WRITE_TOOL["name"]: run_write,
}


def spawn_teammate_thread(name: str, role: str, prompt: str) -> str:
    with _team_lock:
        if name in active_teammates:
            return f"Teammate: {name} already exists."
        active_teammates[name] = True

    system = "\n".join(
        [
            f"You are '{name}', a {role}.",
            f"{PROMPT_SECTIONS['environment']}",
            f"{PROMPT_SECTIONS['workspace']}",
            "Use tools to complete tasks. Send results via send_message to 'lead'. ",
            "Use submit_plan when asked to submit a plan for approval.",
        ]
    )

    def run():
        messages: list[dict[str, Any]] = [{"role": "user", "content": prompt}]

        def _run_send_message(to: str, content: str) -> str:
            BUS.send(name, to, content)
            return "Sent"

        def _run_submit_plan(plan: str):
            return submit_plan(name, plan)

        sub_handlers = {
            **_SUB_HANDLERS,
            SEND_MESSAGE_TOOL["name"]: _run_send_message,
            SUBMIT_PLAN_TOOL["name"]: _run_submit_plan,
        }

        try:
            shutdown_requested = False
            while not shutdown_requested:
                inbox = BUS.read_inbox(name)
                if inbox:
                    should_stop, _ = _process_teammate_inbox(
                        name=name, inbox=inbox, messages=messages
                    )
                    if should_stop:
                        break

                try:
                    response = client.messages.create(
                        model=MODEL,
                        system=system,
                        messages=messages,
                        tools=_SUB_TOOLS,
                        max_tokens=MAX_TOKENS,
                    )
                except Exception:  # noqa: BLE001
                    break
                messages.append({"role": "assistant", "content": response.content})
                tool_calls: list[ToolUseBlock] = [
                    block for block in response.content if block.type == "tool_use"
                ]
                if not tool_calls:
                    while not shutdown_requested:
                        time.sleep(0.5)
                        inbox = BUS.read_inbox(name)
                        if not inbox:
                            continue
                        should_stop, has_new_input = _process_teammate_inbox(
                            name=name, inbox=inbox, messages=messages
                        )
                        if should_stop:
                            shutdown_requested = True
                            break
                        if has_new_input:
                            break
                    continue

                results = []
                for block in tool_calls:
                    handler = sub_handlers.get(block.name)
                    try:
                        output = handler(**block.input) if handler else f"Unknown: {block.name}"
                    except Exception as e:  # noqa: BLE001
                        output = f"Error: {e}"
                    results.append(
                        {"type": "tool_result", "tool_use_id": block.id, "content": str(output)}
                    )

                messages.append({"role": "user", "content": results})
        finally:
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
    return f"Teammate '{name}' spawned as {role}"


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
