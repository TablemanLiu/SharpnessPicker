"""可动态调整并发数的信号量。"""

from __future__ import annotations

import threading


class DynamicSemaphore:
    """许可数可运行时增减的信号量（用于按可用内存动态准入解码）。"""

    def __init__(self, initial: int = 8):
        self._cond = threading.Condition()
        self._permits = max(1, initial)
        self._avail = max(1, initial)

    def acquire(self) -> None:
        with self._cond:
            while self._avail <= 0:
                self._cond.wait()
            self._avail -= 1

    def release(self) -> None:
        with self._cond:
            if self._avail < self._permits:
                self._avail += 1
                self._cond.notify(1)

    def set_permits(self, n: int) -> None:
        with self._cond:
            n = max(1, n)
            if n > self._permits:
                diff = n - self._permits
                self._avail += diff
                self._permits = n
                for _ in range(diff):
                    self._cond.notify(1)
            else:
                self._permits = n
                if self._avail > self._permits:
                    self._avail = self._permits

    @property
    def permits(self) -> int:
        return self._permits
