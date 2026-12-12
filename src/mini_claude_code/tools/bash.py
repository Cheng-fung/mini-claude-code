import subprocess

from mini_claude_code.config import WORKDIR

BASH_TOOL: dict = {
    "name": "bash",
    "description": "Run a shell command",
    "input_schema": {
        "type": "object",
        "properties": {"command": {"type": "string"}},
        "required": ["command"],
    },
}


def run_bash(command: str) -> str:
    dangerous = ("rm -rf /", "sudo", "shutdown", "reboot", "> /dev/")
    if any(d in command for d in dangerous):
        return "Error: Dangerous command blocked"
    timeout = 120
    try:
        r = subprocess.run(
            command,
            check=False,
            shell=True,
            cwd=WORKDIR,
            capture_output=True,
            text=True,
            errors="replace",
            encoding="utf-8",
            timeout=timeout,
        )
        out: str = (r.stdout + r.stderr).strip()
        return out[:50000] if out else "(no output)"
    except subprocess.TimeoutExpired:
        return f"Error: Timeout ({timeout}s)"
    except (FileNotFoundError, OSError) as e:
        return f"Error: {e}"
