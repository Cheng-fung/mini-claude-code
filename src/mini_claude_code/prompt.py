"""
职责：提供系统提示词
"""

import os

from mini_claude_code.config import WORKDIR
from mini_claude_code.skills import list_skills
from mini_claude_code.context import read_memory_index

ENVIRONMENT_PROMPT = (
    "Windows: the bash tool runs through cmd.exe; use cmd.exe syntax, not Unix "
    "Bash or PowerShell syntax"
    if os.name == "nt"
    else "Unix-like: the bash tool runs the system shell"
)

ENVIRONMENT_PROMPT = f"You are a coding agent at {WORKDIR}, Environment: {ENVIRONMENT_PROMPT}. "


def get_system_prompt() -> str:
    skills = list_skills()
    memory_index = read_memory_index()
    memories_section = f"\n\nMemories available:\n{memory_index}" if memory_index else ""
    return (
        f"{ENVIRONMENT_PROMPT}"
        "Before starting any multi-step task, use todo_write to plan your steps. Update status as you go. "
        "For complex sub-problems or broad codebase exploration, use the task tool to spawn a subagent. "
        "When the conversation gets long, or you finish a major phase, call the compact tool with a focus "
        "to summarize earlier history and free context space. "
        f"Skills available:\n{skills}\n"
        "Use load_skill to get full details when needed. "
        f"{memories_section}\n"
        "Relevant memories may be injected into the user message. Respect user preferences from memory. "
    )


def get_subagent_prompt() -> str:
    return (
        f"{ENVIRONMENT_PROMPT}"
        "Complete the task you were given, then return a concise summary. "
        "Do not delegate further. "
    )
