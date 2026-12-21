"""
职责：两级按需技能加载器（Skills Loader）。

- Level 1（常驻轻量目录）：启动时仅扫描 skills/*/SKILL.md 的 YAML Frontmatter 名称与简介，注入系统提示词
- Level 2（按需全文加载）：模型仅在确实需要某技能时调用 load_skill(name) 拉取完整指令，节省上下文 Token
"""

from typing import Any, TypedDict

import yaml

from mini_claude_code.config import SKILLS_DIR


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


class SkillEntry(TypedDict):
    name: str
    description: str
    content: str


SKILL_REGISTRY: dict[str, SkillEntry] = {}


def _scan_skills():
    SKILL_REGISTRY.clear()
    if not SKILLS_DIR.exists():
        return

    for d in sorted(SKILLS_DIR.iterdir(), key=lambda p: p.name):
        if not d.is_dir():
            continue
        manifest = d / "SKILL.md"
        if not manifest.exists():
            continue
        raw = manifest.read_text(encoding="utf-8", errors="replace")
        meta, _ = _parse_frontmatter(raw)

        name = meta.get("name") or d.name
        desc = meta.get("description", raw.split("\n")[0].lstrip("#").strip())
        SKILL_REGISTRY[name] = {
            "name": name,
            "description": desc,
            "content": raw,
        }


def list_skills() -> str:
    if not SKILL_REGISTRY:
        return "(no skills found)"
    return "\n".join([f"- **{s['name']}**: {s['description']}" for s in SKILL_REGISTRY.values()])


LOAD_SKILL_TOOL = {
    "name": "load_skill",
    "description": "Load the full content of a skill by name.",
    "input_schema": {
        "type": "object",
        "properties": {
            "name": {"type": "string"},
        },
        "required": ["name"],
    },
}


def load_skill(name: str) -> str:
    skill = SKILL_REGISTRY.get(name, None)
    return skill["content"] if skill else f"Skill not found: {name}"


_scan_skills()
