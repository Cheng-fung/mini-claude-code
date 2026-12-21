"""
职责：三路径错误恢复与指数退避重试。

对应三类故障恢复路径：
1. 限流/过载（429 / 529）：指数退避 + 随机抖动重试；连续 529 达到阈值时自动切换 FALLBACK_MODEL
2. 上下文超限（prompt too long）：配合 loop.py 触发 reactive_compact 急救压缩
3. 输出截断（max_tokens）：配合 loop.py 先升级输出上限，再发送 CONTINUATION_PROMPT 续写
"""

import random
import time
from collections.abc import Callable

from mini_claude_code.config import FALLBACK_MODEL, MAX_TOKENS, MODEL

DEFAULT_MAX_TOKENS = MAX_TOKENS
ESCALATED_MAX_TOKENS = DEFAULT_MAX_TOKENS * 8
MAX_RECOVERY_RETRIES = 3
MAX_RETRIES = 10
BASE_DELAY_MS = 500
MAX_CONSECUTIVE_529 = 3
CONTINUATION_PROMPT = (
    "Output token limit hit. Resume directly — no apology, no recap. Pick up mid-thought."
)


class RecoveryState:
    def __init__(self):
        self.has_escalated = False
        self.recovery_count = 0
        self.consecutive_529 = 0
        self.has_attempted_reactive_compact = False
        self.current_model = MODEL


def retry_delay(attempt: int, retry_after: float | None = None) -> float:
    """计算指数退避等待秒数（上限 32s，附加 0~25% 随机抖动避免重试雪崩）。"""
    if retry_after is not None:
        return retry_after
    base = min(BASE_DELAY_MS * (2**attempt), 32000) / 1000
    jitter = random.uniform(0, base * 0.25)
    return base + jitter


def with_retry[T](fn: Callable[[], T], state: RecoveryState) -> T:
    """包装单次模型调用：仅拦截可恢复的 429 / 529 异常，其余异常直接上抛给主循环分类处理。"""
    for attempt in range(MAX_RETRIES):
        try:
            result = fn()
            state.consecutive_529 = 0
            return result
        except Exception as e:
            name = type(e).__name__
            msg = str(e).lower()
            if "ratelimit" in name.lower() or "429" in msg:
                delay = retry_delay(attempt)
                print(
                    f"  \033[33m[429 rate limit] retry {attempt + 1}/{MAX_RETRIES},"
                    f" wait {delay:.1f}s\033[0m"
                )
                time.sleep(delay)
                continue

            if "overloaded" in name.lower() or "529" in msg or "overloaded" in msg:
                state.consecutive_529 += 1
                if state.consecutive_529 >= MAX_CONSECUTIVE_529:
                    if FALLBACK_MODEL:
                        state.current_model = FALLBACK_MODEL
                        state.consecutive_529 = 0
                        print(
                            f"  \033[31m[529 x{MAX_CONSECUTIVE_529}]"
                            f" switching to {FALLBACK_MODEL}\033[0m"
                        )
                    else:
                        state.consecutive_529 = 0
                        print(
                            f"  \033[31m[529 x{MAX_CONSECUTIVE_529}]"
                            f" no FALLBACK_MODEL_ID configured, continuing retry\033[0m"
                        )

                delay = retry_delay(attempt)
                print(
                    f"  \033[33m[529 overloaded] retry {attempt + 1}/{MAX_RETRIES},"
                    f" wait {delay:.1f}s\033[0m"
                )
                time.sleep(delay)
                continue

            raise

    raise RuntimeError(f"Max retries ({MAX_RETRIES}) exceeded")


def is_prompt_too_long_error(e: Exception) -> bool:
    msg = str(e).lower()
    return (
        ("prompt" in msg and "long" in msg)
        or "prompt_too_long" in msg
        or "prompt_is_too_long" in msg
        or "too many tokens" in msg
        or "context_length_exceeded" in msg
        or "max_context_window" in msg
    )
