"""One wall-clock recovery allowance shared by concurrently waiting experiments."""
import math
import threading
import time


class ReconnectBudget:
    def __init__(self, seconds):
        if not isinstance(seconds, (int, float)) or isinstance(seconds, bool) or math.isnan(seconds) or seconds < 0:
            raise ValueError('Reconnect budget must be nonnegative or positive infinity')
        self.limit_seconds = seconds
        self._lock = threading.Lock()
        self._recovering = set()
        self._started = None
        self._consumed = 0.0

    def enter(self, token):
        with self._lock:
            if not self._recovering:
                self._started = time.monotonic()
            self._recovering.add(token)

    def leave(self, token):
        with self._lock:
            if token not in self._recovering:
                return
            self._recovering.remove(token)
            if not self._recovering:
                self._consumed += time.monotonic() - self._started
                self._started = None

    def snapshot(self):
        with self._lock:
            consumed = self._consumed + (time.monotonic() - self._started if self._started is not None else 0)
            consumed = min(self.limit_seconds, max(0.0, consumed))
            unlimited = math.isinf(self.limit_seconds)
            return {'limit_seconds': None if unlimited else self.limit_seconds, 'consumed_seconds': consumed,
                    'remaining_seconds': None if unlimited else self.limit_seconds - consumed,
                    'recovering_count': len(self._recovering)}

    def remaining(self):
        remaining = self.snapshot()['remaining_seconds']
        return math.inf if remaining is None else remaining
