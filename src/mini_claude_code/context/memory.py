"""
职责：跨会话持久化记忆系统（.memory/ + MEMORY.md 索引）。

全生命周期分为三步：
1. 召回（select_relevant_memories / load_memories）：每轮开始用模型（失败时降级关键词）筛选相关记忆
2. 提取（extract_memories）：对话结束时提炼新的用户偏好、约束或项目事实写入独立 Markdown 文件
3. 整理（consolidate_memories）：记忆条数超过阈值时合并去重、清理过时条目并重建索引
"""

import json
import re
import time
from enum import StrEnum
from pathlib import Path
from typing import Any, TypedDict

import yaml

from mini_claude_code.config import MEMORY_DIR, MEMORY_INDEX, MODEL, client


class MemoryType(StrEnum):
    USER = "user"
    FEEDBACK = "feedback"
    PROJECT = "project"
    REFERENCE = "reference"


class MemoryEntry(TypedDict):
    filename: str
    name: str
    description: str
    type: MemoryType
    body: str


def _parse_frontmatter(text: str) -> tuple[dict[str, Any], str]:
    if not text.startswith("---"):
        return {}, text

    parts = text.split("---", 2)

    if len(parts) < 3:
        return {}, text

    try:
        meta = yaml.safe_load(parts[1]) or {}
    except yaml.YAMLError:
        meta = {}

    if not isinstance(meta, dict):
        meta = {}
    return meta, parts[2].strip()


def _extract_text(content: Any) -> str:
    if content is None:
        return ""
    if isinstance(content, str) or not isinstance(content, list):
        return str(content)

    parts: list[str] = []
    for b in content:
        if isinstance(b, dict):
            if b.get("type") == "text":
                parts.append(str(b.get("text", "")))
        elif getattr(b, "type", None) == "text":
            parts.append(str(getattr(b, "text", "")))

    return "\n".join(parts)


def _rebuild_index():
    if not MEMORY_DIR.exists():
        return
    lines: list[str] = []
    for f in sorted(MEMORY_DIR.glob("*.md"), key=lambda p: p.name):
        if f.stem == "MEMORY":
            continue
        raw = f.read_text(encoding="utf-8", errors="replace")
        meta, body = _parse_frontmatter(raw)
        name = meta.get("name", f.stem)
        desc = meta.get("description") or body.split("\n")[0][:80]
        lines.append(f"- [{name}]({f.name}) - {desc}")

    MEMORY_INDEX.write_text("\n".join(lines) + "\n" if lines else "", encoding="utf-8")


def write_memory_file(name: str, mem_type: str, description: str, body: str) -> Path:
    MEMORY_DIR.mkdir(parents=True, exist_ok=True)
    if mem_type not in MemoryType:
        mem_type = MemoryType.USER.value
    slug = re.sub(r"[^a-zA-Z0-9_\-\u4e00-\u9fff]+", "-", name.strip().lower()).strip("-")
    if not slug or slug == "memory":
        slug = f"memory-{int(time.time_ns())}"
    filepath = MEMORY_DIR / f"{slug}.md"
    frontmatter = yaml.safe_dump(
        {"name": name, "description": description, "type": mem_type},
        allow_unicode=True,
        sort_keys=False,
    ).strip()
    filepath.write_text(
        f"---\n{frontmatter}\n---\n{body}\n",
        encoding="utf-8",
    )
    _rebuild_index()
    return filepath


def read_memory_index() -> str:
    if not MEMORY_INDEX.exists():
        return ""
    return MEMORY_INDEX.read_text(encoding="utf-8", errors="replace").strip()


def read_memory_file(filename: str) -> str | None:
    path = MEMORY_DIR / filename  # noqa: F811
    if not path.exists():
        return None
    return path.read_text(encoding="utf-8", errors="replace")


def list_memory_files() -> list[MemoryEntry]:
    if not MEMORY_DIR.exists():
        return []

    result: list[MemoryEntry] = []
    for f in sorted(MEMORY_DIR.glob("*.md"), key=lambda p: p.name):
        if f.stem == "MEMORY":
            continue
        raw = f.read_text(encoding="utf-8", errors="replace")
        meta, body = _parse_frontmatter(raw)
        result.append(
            {
                "filename": f.name,
                "name": meta.get("name", f.stem),
                "description": meta.get("description", ""),
                "type": meta.get("type", MemoryType.USER.value),
                "body": body,
            }
        )

    return result


def select_relevant_memories(messages: list[dict[str, Any]], max_items: int = 5) -> list[str]:
    files = list_memory_files()
    if not files:
        return []

    recent_texts: list[str] = []
    for msg in reversed(messages):
        if msg.get("role") != "user":
            continue
        text = _extract_text(msg.get("content", "")).strip()
        if not text:
            continue
        recent_texts.append(text)
        if len(recent_texts) >= 3:
            break

    recent = " ".join(reversed(recent_texts))[:2000]

    if not recent.strip():
        return []

    catalog_lines = []
    for i, f in enumerate(files):
        catalog_lines.append(f"{i}: {f['name']} — {f['description']}")
    catalog = "\n".join(catalog_lines)

    prompt = (
        "Given the recent conversation and the memory catalog below, "
        "select the indices of memories that are clearly relevant. "
        "Return ONLY a JSON array of integers, e.g. [0, 3]. "
        "If none are relevant, return [].\n\n"
        f"Recent conversation:\n{recent}\n\n"
        f"Memory catalog:\n{catalog}"
    )

    try:
        response = client.messages.create(
            model=MODEL, messages=[{"role": "user", "content": prompt}], max_tokens=200
        )
        text = _extract_text(response.content).strip()
        match = re.search(r"\[.*?\]", text, re.DOTALL)
        if match:
            indices = json.loads(match.group())
            selected: list[str] = []
            for idx in indices:
                if isinstance(idx, int) and not isinstance(idx, bool) and 0 <= idx < len(files):
                    selected.append(files[idx]["filename"])
                    if len(selected) >= max_items:
                        break
            return selected
    except Exception:  # noqa: BLE001, S110
        pass

    # LLM 筛选失败或网络异常时降级为简单关键词匹配，避免阻断主循环
    keywords = [w for w in recent.lower().split() if len(w) > 3]
    selected: list[str] = []
    for f in files:
        text = f"{f['name']} {f['description']}".lower()
        if any(kw in text for kw in keywords):
            selected.append(f["filename"])
            if len(selected) >= max_items:
                break
    return selected


def load_memories(messages: list[dict[str, Any]]) -> str:
    selected_files = select_relevant_memories(messages)
    if not selected_files:
        return ""

    parts = ["<relevant_memories>"]
    for filename in selected_files:
        content = read_memory_file(filename)
        if not content:
            continue
        parts.append(content)
    if len(parts) == 1:
        return ""
    parts.append("</relevant_memories>")
    return "\n\n".join(parts)


def extract_memories(messages: list[dict[str, Any]]) -> None:
    dialogue_parts = []
    for message in messages[-10:]:
        content = message.get("content")
        raw = _extract_text(content).strip()
        if not raw:
            continue
        role = message.get("role") or "?"
        dialogue_parts.append(f"{role}: {raw}")
    dialogue = "\n".join(dialogue_parts)

    if not dialogue.strip():
        return

    existing = list_memory_files()
    existing_desc = (
        "\n".join(f"- {m['name']}: {m['description']}" for m in existing) if existing else "(none)"
    )

    prompt = (
        "Extract user preferences, constraints, or project facts from this dialogue.\n"
        "Return a JSON array. Each item: {name, type, description, body}.\n"
        "- name: short kebab-case identifier (e.g. 'user-preference-tabs')\n"
        "- type: one of 'user' (user preference), 'feedback' (guidance), "
        "'project' (project fact), 'reference' (external pointer)\n"
        "- description: one-line summary for index lookup\n"
        "- body: full detail in markdown\n"
        "If nothing new or already covered by existing memories, return [].\n\n"
        f"Existing memories:\n{existing_desc}\n\n"
        f"Dialogue:\n{dialogue[:4000]}"
    )

    try:
        response = client.messages.create(
            model=MODEL, messages=[{"role": "user", "content": prompt}], max_tokens=800
        )
        text = _extract_text(response.content).strip()
        match = re.search(r"\[.*\]", text, re.DOTALL)
        if not match:
            return
        items = json.loads(match.group())
        cnt = 0
        for item in items:
            name = item.get("name") or f"memory_{int(time.time_ns())}"
            mem_type = item.get("type") or MemoryType.USER.value
            desc = item.get("description") or ""
            body = item.get("body") or ""
            if desc and body:
                write_memory_file(name, mem_type, desc, body)
                cnt += 1
        if cnt > 0:
            print(f"\n\033[33m[Memory: extracted {cnt} new memories]\033[0m")
    except Exception:  # noqa: BLE001, S110
        pass


CONSOLIDATE_THRESHOLD = 10


def consolidate_memories() -> None:
    files = list_memory_files()
    if len(files) <= CONSOLIDATE_THRESHOLD:
        return
    catalog = "\n\n".join(
        f"## {f['filename']}\nname: {f['name']}\ndescription: {f['description']}\nbody: {f['body']}"
        for f in files
    )
    prompt = (
        "Consolidate the following memory files. Rules:\n"
        "1. Merge duplicates into one\n"
        "2. Remove outdated/contradicted memories\n"
        "3. Keep the total under 30 memories\n"
        "4. Preserve important user preferences above all\n"
        "Return a JSON array. Each item: {name, type, description, body}.\n\n"
        f"{catalog[:16000]}"
    )

    try:
        response = client.messages.create(
            model=MODEL, messages=[{"role": "user", "content": prompt}], max_tokens=3000
        )
        text = _extract_text(response.content).strip()
        match = re.search(r"\[.*\]", text, re.DOTALL)
        if not match:
            return
        items = json.loads(match.group())
        if not isinstance(items, list):
            return

        valid_items: list[tuple] = []
        for item in items:
            if not isinstance(item, dict):
                continue
            desc = item.get("description") or ""
            body = item.get("body") or ""
            if desc and body:
                name = item.get("name") or f"memory_{int(time.time_ns())}"
                mem_type = item.get("type") or MemoryType.USER.value
                valid_items.append((name, mem_type, desc, body))
        if not valid_items:
            return

        # 全部校验通过后才替换磁盘上的旧记忆文件，避免解析失败导致记忆丢失
        for path in MEMORY_DIR.glob("*.md"):
            if path.stem == "MEMORY":
                continue
            path.unlink()

        for name, mem_type, desc, body in valid_items:
            write_memory_file(name, mem_type, desc, body)

        print(f"\n\033[33m[Memory: consolidated {len(files)} → {len(valid_items)} memories]\033[0m")
    except Exception:  # noqa: BLE001, S110
        pass
