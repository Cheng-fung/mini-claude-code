"""
职责：工作区沙箱内的文件系统工具（read_file / write_file / edit_file / glob）。

所有路径操作均经由 safe_path() 校验必须位于 base（默认 WORKDIR 或 Teammate 的 worktree 目录）之内，
防止路径穿越访问工作区之外的敏感文件。
"""

import glob as glob_module
from pathlib import Path

from mini_claude_code.config import WORKDIR


def safe_path(p: str, cwd: Path | None = None) -> Path:
    """将相对路径解析到 base（cwd 或 WORKDIR）下，并强制校验不得逃逸出根目录。"""
    base = (cwd or WORKDIR).resolve()
    path = (base / p).resolve()
    if not path.is_relative_to(base):
        raise ValueError(f"Path escapes workspace: {p}")
    return path


READ_TOOL = {
    "name": "read_file",
    "description": "Read file contents.",
    "input_schema": {
        "type": "object",
        "properties": {
            "path": {
                "type": "string",
            },
            "limit": {
                "type": "integer",
            },
            "offset": {
                "type": "integer",
            },
        },
        "required": ["path"],
    },
}


def run_read(path: str, limit: int | None = None, offset: int = 0, cwd: Path | None = None) -> str:
    try:
        lines = safe_path(path, cwd).read_text(encoding="utf-8", errors="replace").splitlines()
        start = max(0, int(offset or 0))
        lines = lines[start:]
        if limit is not None and limit < len(lines):
            lines = lines[:limit] + [f"{len(lines) - limit} more lines"]
        return "\n".join(lines)
    except Exception as e:  # noqa: BLE001
        return f"Error: {e}"


WRITE_TOOL = {
    "name": "write_file",
    "description": "Write content to file.",
    "input_schema": {
        "type": "object",
        "properties": {
            "path": {
                "type": "string",
            },
            "content": {
                "type": "string",
            },
        },
        "required": ["path", "content"],
    },
}


def run_write(path: str, content: str, cwd: Path | None = None) -> str:
    try:
        file_path = safe_path(path, cwd)
        file_path.parent.mkdir(parents=True, exist_ok=True)
        file_path.write_text(content, encoding="utf-8")
        return f"Wrote {len(content)} bytes to {path}"
    except Exception as e:  # noqa: BLE001
        return f"Error: {e}"


EDIT_TOOL = {
    "name": "edit_file",
    "description": "Replace text in file once.",
    "input_schema": {
        "type": "object",
        "properties": {
            "path": {
                "type": "string",
            },
            "old_text": {
                "type": "string",
            },
            "new_text": {
                "type": "string",
            },
        },
        "required": ["path", "old_text", "new_text"],
    },
}


def run_edit(path: str, old_text: str, new_text: str, cwd: Path | None = None) -> str:
    try:
        file_path = safe_path(path, cwd)
        text = file_path.read_text(encoding="utf-8", errors="replace")
        if old_text not in text:
            return f"Error: text not found in {path}"
        file_path.write_text(text.replace(old_text, new_text, 1), encoding="utf-8")
        return f"Edited {path}"
    except Exception as e:  # noqa: BLE001
        return f"Error: {e}"


GLOB_TOOL = {
    "name": "glob",
    "description": "Find files by pattern.",
    "input_schema": {
        "type": "object",
        "properties": {
            "pattern": {
                "type": "string",
            },
        },
        "required": ["pattern"],
    },
}


def run_glob(pattern: str, cwd: Path | None = None) -> str:
    try:
        base = (cwd or WORKDIR).resolve()
        results: list[str] = []
        for match in glob_module.glob(pattern, root_dir=base, recursive=True):
            if not (base / match).resolve().is_relative_to(base):
                continue
            results.append(match)
        return "\n".join(results) if results else "(no matches)"
    except Exception as e:  # noqa: BLE001
        return f"Error: {e}"
