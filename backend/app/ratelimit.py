"""In-memory sliding-window rate limiter (per client IP)."""
import math
import time
from collections import defaultdict, deque

from fastapi import HTTPException, Request


class SlidingWindowLimiter:
    def __init__(self, limit: int, window_s: float = 60.0) -> None:
        self.limit = limit
        self.window_s = window_s
        self._hits: dict[str, deque[float]] = defaultdict(deque)

    def check(self, key: str) -> float | None:
        """Record a hit; return seconds to wait if over the limit."""
        now = time.monotonic()
        hits = self._hits[key]
        while hits and now - hits[0] > self.window_s:
            hits.popleft()
        if len(hits) >= self.limit:
            return self.window_s - (now - hits[0])
        hits.append(now)
        return None


def client_key(request: Request) -> str:
    forwarded = request.headers.get("x-forwarded-for")
    if forwarded:
        return forwarded.split(",")[0].strip()
    return request.client.host if request.client else "unknown"


def make_dependency(limiter: SlidingWindowLimiter):
    async def dependency(request: Request) -> None:
        wait = limiter.check(client_key(request))
        if wait is not None:
            seconds = max(1, math.ceil(wait))
            raise HTTPException(
                status_code=429,
                detail={
                    "code": "rate_limited",
                    "message": f"Too many requests. Try again in {seconds}s.",
                    "retryable": True,
                    "retry_after": seconds,
                },
                headers={"Retry-After": str(seconds)},
            )

    return dependency
