"""Rate limiting за алгоритмом token bucket (розділ 10.4, NFR-05).

У прототипі відра живуть у пам'яті процесу. У цільовій системі той самий алгоритм
виконується Lua-скриптом у Redis, щоб ліміт був спільним для всіх реплік API Gateway.
"""
from __future__ import annotations

import math
import threading
import time
from dataclasses import dataclass


@dataclass(frozen=True)
class Limit:
    name: str
    capacity: int          # скільки запитів можна зробити поспіль
    per_seconds: float     # за який час відро наповнюється повністю

    @property
    def rate(self) -> float:
        return self.capacity / self.per_seconds


# Ліміти з NFR-05
GENERAL = Limit("general", 100, 60)       # 100 запитів/хв на користувача або IP
AI_SEARCH = Limit("ai_search", 10, 60)    # 10 AI-пошуків/хв на користувача
LOGIN = Limit("login", 5, 60)             # 5 спроб входу/хв з однієї IP-адреси


class TokenBucketLimiter:
    def __init__(self, clock=time.monotonic) -> None:
        self._clock = clock
        self._buckets: dict[tuple[str, str], tuple[float, float]] = {}
        self._lock = threading.Lock()

    def hit(self, limit: Limit, key: str) -> tuple[bool, int]:
        """Забирає один токен. Повертає (дозволено, через скільки секунд повторити)."""
        now = self._clock()
        bucket_key = (limit.name, key)
        with self._lock:
            tokens, updated = self._buckets.get(bucket_key, (float(limit.capacity), now))
            tokens = min(float(limit.capacity), tokens + (now - updated) * limit.rate)
            if tokens >= 1.0:
                self._buckets[bucket_key] = (tokens - 1.0, now)
                return True, 0
            self._buckets[bucket_key] = (tokens, now)
            retry_after = math.ceil((1.0 - tokens) / limit.rate)
            return False, max(1, retry_after)

    def reset(self) -> None:
        with self._lock:
            self._buckets.clear()
