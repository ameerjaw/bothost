import time
from collections import deque


class Limiter:
    """نافذة زمنية منزلقة بسيطة في الذاكرة مع تنظيف دوري حتى لا تكبر."""

    def __init__(self, limit: int, window: float, clock=time.monotonic):
        self.limit, self.window, self.clock = limit, window, clock
        self.h: dict[str, deque] = {}
        self._n = 0

    def _prune(self, key, now):
        dq = self.h.get(key)
        if dq is None:
            return None
        while dq and now - dq[0] > self.window:
            dq.popleft()
        if not dq:
            del self.h[key]
            return None
        return dq

    def allowed(self, key) -> bool:
        dq = self._prune(key, self.clock())
        return dq is None or len(dq) < self.limit

    def hit(self, key):
        now = self.clock()
        self._prune(key, now)
        self.h.setdefault(key, deque()).append(now)
        self._n += 1
        if self._n % 500 == 0:
            for k in list(self.h):
                self._prune(k, now)

    def reset(self, key):
        self.h.pop(key, None)
