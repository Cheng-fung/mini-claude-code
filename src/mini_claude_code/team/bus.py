"""
职责：基于本地 JSONL 文件的跨 Agent 消息总线（.mailboxes/{agent}.jsonl）。

每个 Agent 独占一个邮箱文件，send 追加写、read_inbox 一次性读空并删除文件，
由内部 _lock 保证多线程收发原子性，解耦 Lead 与各个后台 Teammate。
"""

import json
import threading
import time
from pathlib import Path
from typing import Any

from mini_claude_code.config import MAILBOX_DIR


class MessageBus:
    def __init__(self):
        self._lock = threading.Lock()

    def _inbox_path(self, agent: str) -> Path:
        safe_name = Path(agent.strip()).name
        if not safe_name or safe_name in (".", ".."):
            raise ValueError(f"Invalid agent name: {agent!r}")
        return MAILBOX_DIR / f"{safe_name}.jsonl"

    def send(
        self,
        from_agent: str,
        to_agent: str,
        content: str,
        msg_type: str = "message",
        metadata: dict[str, Any] | None = None,
    ):
        with self._lock:
            msg = {
                "from": from_agent,
                "to": to_agent,
                "content": content,
                "type": msg_type,
                "ts": time.time(),
                "metadata": metadata or {},
            }
            MAILBOX_DIR.mkdir(parents=True, exist_ok=True)
            inbox = self._inbox_path(to_agent)
            with open(inbox, "a", encoding="utf-8") as f:
                f.write(json.dumps(msg, ensure_ascii=False) + "\n")
        print(f"  \033[33m[bus] {from_agent} → {to_agent}: ({msg_type}) {content[:50]}\033[0m")

    def clear_inbox(self, agent: str) -> None:
        with self._lock:
            inbox = self._inbox_path(agent)
            if inbox.exists():
                inbox.unlink()

    def clear_all(self) -> None:
        with self._lock:
            if not MAILBOX_DIR.exists():
                return
            for path in MAILBOX_DIR.glob("*.jsonl"):
                path.unlink(missing_ok=True)

    def read_inbox(self, agent: str) -> list[dict[str, Any]]:
        with self._lock:
            inbox = self._inbox_path(agent)
            if not inbox.exists():
                return []
            lines = inbox.read_text(encoding="utf-8").splitlines()
            msgs = [json.loads(line) for line in lines if line.strip()]
            inbox.unlink()
            return msgs

    def has_inbox(self, agent: str) -> bool:
        with self._lock:
            inbox = self._inbox_path(agent)
            return inbox.exists() and inbox.stat().st_size > 0


BUS = MessageBus()
