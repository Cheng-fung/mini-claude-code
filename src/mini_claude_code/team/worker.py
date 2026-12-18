import json
import threading
from collections.abc import Callable
from typing import Any, TypedDict

from anthropic.types import ToolUseBlock

from mini_claude_code.config import MAX_TOKENS, MODEL, client
from mini_claude_code.prompt import PROMPT_SECTIONS
from mini_claude_code.team.bus import BUS
from mini_claude_code.tools import BASH_TOOL, READ_TOOL, WRITE_TOOL, run_bash, run_read, run_write

active_teammates: dict[str, bool] = {}
_team_lock = threading.Lock()


def _inject_inbox(messages: list[dict[str, Any]], inbox: list[dict[str, Any]]) -> None:
    text = f"<inbox>{json.dumps(inbox, ensure_ascii=False)}</inbox>"
    if messages and messages[-1]["role"] == "user":
        content = messages[-1]["content"]
        if isinstance(content, str):
            messages[-1]["content"] += "\n\n" + text
        elif isinstance(content, list):
            content.append({"type": "text", "text": text})
    else:
        messages.append({"role": "user", "content": text})


class TeamTool(TypedDict):
    name: str
    description: str
    input_schema: dict[str, Any]


SEND_MESSAGE_TOOL: TeamTool = {
    "name": "send_message",
    "description": "Send a message to a teammate via MessageBus.",
    "input_schema": {
        "type": "object",
        "properties": {"to": {"type": "string"}, "content": {"type": "string"}},
        "required": ["to", "content"],
    },
}

_SUB_TOOLS = [BASH_TOOL, WRITE_TOOL, READ_TOOL, SEND_MESSAGE_TOOL]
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
            "Use tools to complete tasks. Send results via send_message to 'lead'.",
        ]
    )

    def run():
        messages: list[dict[str, Any]] = [{"role": "user", "content": prompt}]

        def _run_send_message(to: str, content: str) -> str:
            BUS.send(name, to, content)
            return "Sent"

        sub_handlers = {**_SUB_HANDLERS, SEND_MESSAGE_TOOL["name"]: _run_send_message}

        try:
            for _ in range(10):
                inbox = BUS.read_inbox(name)
                if inbox:
                    _inject_inbox(messages, inbox)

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
                    break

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

            BUS.send(name, "lead", summary, "result")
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
    "description": "Check Lead's inbox for teammate messages.",
    "input_schema": {"type": "object", "properties": {}, "required": []},
}


def run_spawn_teammate(name: str, role: str, prompt: str) -> str:
    return spawn_teammate_thread(name, role, prompt)


def run_send_message(to: str, content: str) -> str:
    BUS.send("lead", to, content)
    return f"Sent to {to}"


def run_check_inbox() -> str:
    msgs = BUS.read_inbox("lead")
    if not msgs:
        return "(inbox empty)"
    return "\n".join(f"  [{m['from']}] {m['content'][:200]}" for m in msgs)


TEAM_TOOLS = [SPAWN_TEAMMATE_TOOL, SEND_MESSAGE_TOOL, CHECK_INBOX_TOOL]
TEAM_TOOL_HANDLERS: dict[str, Callable[..., str]] = {
    SPAWN_TEAMMATE_TOOL["name"]: run_spawn_teammate,
    SEND_MESSAGE_TOOL["name"]: run_send_message,
    CHECK_INBOX_TOOL["name"]: run_check_inbox,
}
