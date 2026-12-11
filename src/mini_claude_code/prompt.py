"""
职责：提供系统提示词
"""
import os

ENVIRONMENT_PROMPT = (
    "Windows: the bash tool runs through cmd.exe; use cmd.exe syntax, not Unix "
    "Bash or PowerShell syntax"
    if os.name == "nt"
    else "Unix-like: the bash tool runs the system shell"
)


def get_system_prompt() -> str:
    return (
        f"当前工作目录:{os.getcwd()}, Environment: {ENVIRONMENT_PROMPT}. "
        "Use bash to solve tasks. Act, don't explain."
    )
