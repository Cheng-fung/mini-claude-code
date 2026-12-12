from collections.abc import Callable
from enum import StrEnum
from typing import Any, TypedDict

from anthropic.types import ToolUseBlock

from mini_claude_code.config import WORKDIR
from mini_claude_code.tools.bash import BASH_TOOL
from mini_claude_code.tools.filesystem import EDIT_TOOL, WRITE_TOOL

DENY_LIST = ("rm -rf /", "sudo", "shutdown", "reboot", "mkfs", "dd if=", "> /dev/sda")


def check_deny_list(command: str) -> str | None:
    for pattern in DENY_LIST:
        if pattern in command:
            return f"Blocked: '{pattern}' is on the deny list"
    return None


class PermissionRule(TypedDict):
    tools: list[str]
    check: Callable[[dict[str, Any]], bool]
    message: str


PERMISSION_RULES: list[PermissionRule] = [
    {
        "tools": [WRITE_TOOL["name"], EDIT_TOOL["name"]],
        "check": lambda args: (
            not (WORKDIR / args.get("path", "")).resolve().is_relative_to(WORKDIR)
        ),
        "message": "Writing outside workspace",
    },
    {
        "tools": [BASH_TOOL["name"]],
        "check": lambda args: any(
            kw in args.get("command", "") for kw in ("rm ", "> /etc/", "chmod 777", "del ", "rmdir ")
        ),
        "message": "Potentially destructive command",
    },
]


def check_rules(tool_name: str, args: dict[str, Any]) -> str | None:
    for rule in PERMISSION_RULES:
        if tool_name in rule["tools"] and rule["check"](args):
            return rule["message"]
    return None


class UserChoice(StrEnum):
    ALLOW = "allow"
    DENY = "deny"


def ask_user(tool_name: str, args: dict[str, Any], reason: str) -> UserChoice:
    try:
        print(f"\n\033[33m⚠  {reason}\033[0m")
        print(f"{tool_name}({args})")
        choice = input("   Allow? [y/N] ").strip().lower()
        return UserChoice.ALLOW if choice in ("y", "yes") else UserChoice.DENY
    except EOFError, KeyboardInterrupt:
        return UserChoice.DENY


def check_permission(block: ToolUseBlock) -> bool:
    if block.name == BASH_TOOL["name"]:
        command = block.input.get("command", "")
        if isinstance(command, str):
            reason = check_deny_list(command)
            if reason:
                print(f"\n\033[31m⛔ {reason}\033[0m")
                return False
        else:
            return False

    reason = check_rules(block.name, block.input)

    if reason:
        decision = ask_user(block.name, block.input, reason)
        if decision == UserChoice.DENY:
            return False

    return True
