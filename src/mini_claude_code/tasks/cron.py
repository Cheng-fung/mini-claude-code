"""
职责：5 字段 Cron 定时调度器（minute hour dom month dow）与持久化存储。

后台守护线程每秒检查到期任务并写入内存 cron_queue（同一分钟内每条任务仅触发一次）；
由主循环或 CLI 的 queue_processor_loop 消费并作为 [Scheduled] 消息注入对话。
"""

import json
import random
import threading
from collections.abc import Callable
from dataclasses import asdict, dataclass
from datetime import datetime
from time import sleep
from typing import Any, TypedDict

from mini_claude_code.config import CRON_STORE_PATH


@dataclass
class CronJob:
    id: str
    cron: str
    prompt: str
    recurring: bool
    durable: bool


scheduled_jobs: dict[str, CronJob] = {}
cron_queue: list[CronJob] = []
cron_lock = threading.Lock()
_last_fired: dict[str, str] = {}
_scheduler_thread: threading.Thread | None = None


def _cron_field_matches(field: str, value: int) -> bool:
    if field == "*":
        return True
    if field.startswith("*/"):
        step = int(field[2:])
        return step > 0 and value % step == 0
    if "," in field:
        return any(_cron_field_matches(f.strip(), value) for f in field.split(","))
    if "-" in field:
        lo, hi = field.split("-")
        return int(lo) <= value <= int(hi)
    return value == int(field)


def cron_matches(cron_expr: str, dt: datetime) -> bool:
    fields = cron_expr.strip().split()
    if len(fields) != 5:
        return False
    minute, hour, dom, month, dow = fields
    dow_val = (dt.weekday() + 1) % 7

    m = _cron_field_matches(minute, dt.minute)
    h = _cron_field_matches(hour, dt.hour)
    dom_ok = _cron_field_matches(dom, dt.day)
    month_ok = _cron_field_matches(month, dt.month)
    dow_ok = _cron_field_matches(dow, dow_val)

    if not (m and h and month_ok):
        return False
    dom_unconstrained = dom == "*"
    dow_unconstrained = dow == "*"
    if dom_unconstrained and dow_unconstrained:
        return True
    if dom_unconstrained:
        return dow_ok
    if dow_unconstrained:
        return dom_ok
    return dom_ok or dow_ok


def _validate_cron_field(field: str, lo: int, hi: int) -> str | None:
    if field == "*":
        return None
    if field.startswith("*/"):
        step_str = field[2:]
        if not step_str.isdigit():
            return f"Invalid step: {field}"
        step = int(step_str)
        if step <= 0:
            return f"Step must be > 0: {field}"
        return None
    if "," in field:
        for part in field.split(","):
            err = _validate_cron_field(part.strip(), lo, hi)
            if err:
                return err
        return None
    if "-" in field:
        parts = field.split("-", 1)
        if not parts[0].isdigit() or not parts[1].isdigit():
            return f"Invalid range: {field}"
        a, b = int(parts[0]), int(parts[1])
        if a < lo or a > hi or b < lo or b > hi:
            return f"Range {field} out of bounds [{lo}-{hi}]"
        if a > b:
            return f"Range start > end: {field}"
        return None
    if not field.isdigit():
        return f"Invalid field: {field}"
    val = int(field)
    if val < lo or val > hi:
        return f"Value {val} out of bounds [{lo}-{hi}]"
    return None


def validate_cron(cron_expr: str) -> str | None:
    """Validate a cron expression. Returns error message or None."""
    fields = cron_expr.strip().split()
    if len(fields) != 5:
        return f"Expected 5 fields, got {len(fields)}"
    bounds = [(0, 59), (0, 23), (1, 31), (1, 12), (0, 6)]
    names = ["minute", "hour", "day-of-month", "month", "day-of-week"]
    for field, (lo, hi), name in zip(fields, bounds, names):
        err = _validate_cron_field(field, lo, hi)
        if err:
            return f"{name}: {err}"
    return None


def _save_durable_jobs_locked() -> None:
    """仅在已持有 cron_lock 时调用（非重入锁），将 durable=True 的定时任务落盘。"""
    durable = [asdict(j) for j in scheduled_jobs.values() if j.durable]
    CRON_STORE_PATH.write_text(json.dumps(durable, indent=2, ensure_ascii=False), encoding="utf-8")


def load_durable_jobs() -> None:
    if not CRON_STORE_PATH.exists():
        return
    with cron_lock:
        try:
            raw = CRON_STORE_PATH.read_text(encoding="utf-8")
            jobs = json.loads(raw)

            valid = []
            for j in jobs:
                job = CronJob(**j)
                err = validate_cron(job.cron)
                if err:
                    print(f"  \033[31m[cron] skipping invalid job {job.id}: {err}\033[0m")
                    continue
                scheduled_jobs[job.id] = job
                valid.append(job)
            if valid:
                print(f"  \033[35m[cron] loaded {len(valid)} durable job(s)\033[0m")
        except Exception as e:  # noqa: BLE001, S110
            print(f"  \033[31m[cron] failed to load durable jobs: {e}\033[0m")


def schedule_job(
        cron: str, prompt: str, recurring: bool = True, durable: bool = True
) -> CronJob | str:
    err = validate_cron(cron)
    if err:
        return err

    job = CronJob(
        id=f"cron_{random.randint(0, 999999):06d}",
        cron=cron,
        prompt=prompt,
        recurring=recurring,
        durable=durable,
    )

    with cron_lock:
        scheduled_jobs[job.id] = job
        if durable:
            _save_durable_jobs_locked()

    return job


def cancel_job(job_id: str) -> str:
    with cron_lock:
        job = scheduled_jobs.pop(job_id, None)
        _last_fired.pop(job_id, None)
        if job and job.durable:
            _save_durable_jobs_locked()
    if not job:
        return f"Job {job_id} not found"
    print(f"  \033[31m[cron cancel] {job_id}\033[0m")
    return f"Cancelled {job_id}"


def cron_scheduler_loop() -> None:
    while True:
        sleep(1)
        now = datetime.now()
        minute_marker = now.strftime("%Y-%m-%d %H:%M")
        with cron_lock:
            dirty_durable = False
            # 遍历 values() 快照，避免 one-shot 任务触发后 pop() 导致字典迭代抛出 RuntimeError
            for job in list(scheduled_jobs.values()):
                try:
                    if not cron_matches(job.cron, now):
                        continue
                    if _last_fired.get(job.id) != minute_marker:
                        cron_queue.append(job)
                        _last_fired[job.id] = minute_marker
                        print(f"  \033[35m[cron fire] {job.id} → {job.prompt[:40]}\033[0m")
                        if not job.recurring:
                            scheduled_jobs.pop(job.id, None)
                            _last_fired.pop(job.id, None)
                            if job.durable:
                                dirty_durable = True
                except Exception as e:  # noqa: BLE001
                    print(f"  \033[31m[cron error] {job.id}: {e}\033[0m")
            if dirty_durable:
                _save_durable_jobs_locked()


def start_cron_scheduler() -> None:
    global _scheduler_thread
    load_durable_jobs()
    with cron_lock:
        if _scheduler_thread is not None and _scheduler_thread.is_alive():
            return
        t = threading.Thread(target=cron_scheduler_loop, daemon=True)
        t.start()
        _scheduler_thread = t


def consume_cron_queue() -> list[CronJob]:
    with cron_lock:
        fired = cron_queue.copy()
        cron_queue.clear()
    return fired


def has_cron_queue() -> bool:
    with cron_lock:
        return len(cron_queue) > 0


def list_cron_jobs() -> list[CronJob]:
    with cron_lock:
        return list(scheduled_jobs.values())


def run_schedule_cron(
        cron: str,
        prompt: str,
        recurring: bool = True,
        durable: bool = True,
) -> str:
    result = schedule_job(cron, prompt, recurring, durable)
    if isinstance(result, str):
        return f"Error: {result}"
    return f"Scheduled {result.id}: '{cron}' → {prompt}"


def run_list_crons() -> str:
    jobs = list_cron_jobs()
    if not jobs:
        return "No cron jobs. Use schedule_cron to add one."
    return "\n".join(
        (
            f"  {j.id}: '{j.cron}' → {j.prompt[:40]} "
            f"[{'recurring' if j.recurring else 'one-shot'}, {'durable' if j.durable else 'session'}]"
        )
        for j in jobs
    )


def run_cancel_cron(job_id: str) -> str:
    return cancel_job(job_id)


class CronTool(TypedDict):
    name: str
    description: str
    input_schema: dict[str, Any]


SCHEDULE_CRON_TOOL: CronTool = {
    "name": "schedule_cron",
    "description": "Schedule a cron job. cron is 5-field: min hour dom month dow.",
    "input_schema": {
        "type": "object",
        "properties": {
            "cron": {"type": "string", "description": "5-field cron expression"},
            "prompt": {"type": "string", "description": "Message to inject when fired"},
            "recurring": {"type": "boolean", "description": "True=recurring, False=one-shot"},
            "durable": {"type": "boolean", "description": "True=persist to disk"},
        },
        "required": ["cron", "prompt"],
    },
}
LIST_CRONS_TOOL: CronTool = {
    "name": "list_crons",
    "description": "List all registered cron jobs.",
    "input_schema": {"type": "object", "properties": {}, "required": []},
}
CANCEL_CRON_TOOL: CronTool = {
    "name": "cancel_cron",
    "description": "Cancel a cron job by ID.",
    "input_schema": {
        "type": "object",
        "properties": {"job_id": {"type": "string"}},
        "required": ["job_id"],
    },
}

CRON_TOOLS = [
    SCHEDULE_CRON_TOOL,
    LIST_CRONS_TOOL,
    CANCEL_CRON_TOOL,
]

CRON_TOOL_HANDLERS: dict[str, Callable[..., str]] = {
    SCHEDULE_CRON_TOOL["name"]: run_schedule_cron,
    LIST_CRONS_TOOL["name"]: run_list_crons,
    CANCEL_CRON_TOOL["name"]: run_cancel_cron,
}
