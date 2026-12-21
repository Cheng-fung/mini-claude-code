"""
职责：Shell 命令执行工具（bash），支持自定义 cwd（用于 Git Worktree 隔离）与编码兼容解码。
"""

import locale
import subprocess
from pathlib import Path

from mini_claude_code.config import WORKDIR

BASH_TOOL: dict = {
    "name": "bash",
    "description": "Run a shell command",
    "input_schema": {
        "type": "object",
        "properties": {
            "command": {"type": "string"},
            "run_in_background": {
                "type": "boolean",
                "description": "Run this command asynchronously in the background if it may take a long time.",
            },
        },
        "required": ["command"],
    },
}


def _decode_output(data: bytes) -> str:
    """优先按 UTF-8 解码，Windows 下 cmd.exe 输出非 UTF-8 字节时自动回退系统本地编码（如 GBK）。"""
    try:
        return data.decode("utf-8")
    except UnicodeDecodeError:
        return data.decode(locale.getpreferredencoding(False), errors="replace")


def run_bash(command: str, run_in_background: bool = False, cwd: Path | None = None) -> str:
    timeout = 120
    try:
        r = subprocess.run(
            command,
            check=False,
            shell=True,
            cwd=cwd or WORKDIR,
            capture_output=True,
            timeout=timeout,
        )
        out: str = (_decode_output(r.stdout) + _decode_output(r.stderr)).strip()
        return out[:50000] if out else "(no output)"
    except subprocess.TimeoutExpired:
        return f"Error: Timeout ({timeout}s)"
    except (FileNotFoundError, OSError) as e:
        return f"Error: {e}"
