"""
职责：提供系统提示词
"""

import os

from mini_claude_code.config import WORKDIR

ENVIRONMENT_PROMPT = (
    "Windows: the bash tool runs through cmd.exe; use cmd.exe syntax, not Unix "
    "Bash or PowerShell syntax"
    if os.name == "nt"
    else "Unix-like: the bash tool runs the system shell"
)


def get_system_prompt() -> str:
    return (
        f"当前工作目录:{WORKDIR}, Environment: {ENVIRONMENT_PROMPT}. "
        "All destructive operations require user approval. "
        "Before starting any multi-step task, use todo_write to plan your steps. Update status as you go. "
    )
