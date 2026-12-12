import locale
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

def _decode_output(data: bytes) -> str:
    try:
        return data.decode("utf-8")
    except UnicodeDecodeError:
        return data.decode(locale.getpreferredencoding(False), errors="replace")

def run_bash(command: str) -> str:
    timeout = 120
    try:
        r = subprocess.run(
            command,
            check=False,
            shell=True,
            cwd=WORKDIR,
            capture_output=True,
            timeout=timeout,
        )
        # out: str = (r.stdout + r.stderr).strip()
        out: str = (_decode_output(r.stdout) + _decode_output(r.stderr)).strip()
        return out[:50000] if out else "(no output)"
    except subprocess.TimeoutExpired:
        return f"Error: Timeout ({timeout}s)"
    except (FileNotFoundError, OSError) as e:
        return f"Error: {e}"
