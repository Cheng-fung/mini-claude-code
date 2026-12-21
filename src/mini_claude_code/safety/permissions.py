"""
职责：工具执行前的三道安全门（Deny List 硬拦截 → 规则/MCP 风险匹配 → 人工交互确认）。

本身只提供无状态判定函数，通过 safety/hooks.py 中的 permission_hook 接入 PreToolUse 生命周期。
"""

from collections.abc import Callable
from enum import StrEnum
from typing import Any, TypedDict

from mini_claude_code.config import WORKDIR
from mini_claude_code.tools import BASH_TOOL, EDIT_TOOL, WRITE_TOOL

# 命中后无条件拒绝执行的高危命令黑名单（第一道硬门）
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
            kw in args.get("command", "")
            for kw in ("rm ", "> /etc/", "chmod 777", "del ", "rmdir ")
        ),
        "message": "Potentially destructive command",
    },
]

# 命中以下关键字的 MCP 工具视为潜在破坏性操作，自动升级为人工确认（只读 MCP 工具静默放行）
MCP_DESTRUCTIVE_KEYWORDS = (
    "delete",
    "remove",
    "drop",
    "deploy",
    "trigger",
    "write",
    "edit",
    "move",
    "exec",
    "push",
    "destroy",
)


def check_rules(tool_name: str, args: dict[str, Any]) -> str | None:
    for rule in PERMISSION_RULES:
        if tool_name in rule["tools"] and rule["check"](args):
            return rule["message"]

    if tool_name.startswith("mcp__"):
        lower_name = tool_name.lower()
        if any(kw in lower_name for kw in MCP_DESTRUCTIVE_KEYWORDS):
            return f"Potentially destructive MCP tool: {tool_name}"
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
