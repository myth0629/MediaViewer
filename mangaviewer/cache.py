"""바이트 상한이 있는 LRU 캐시. 개수가 아니라 실제 메모리 크기로 제한해야 큰 페이지에서도 안전하다."""
from __future__ import annotations

from collections import OrderedDict


def pixmap_bytes(pm) -> int:
    return pm.width() * pm.height() * max(1, pm.depth()) // 8


class ByteLRU:
    def __init__(self, max_bytes: int, sizeof=pixmap_bytes):
        self.max_bytes = max_bytes
        self.sizeof = sizeof
        self._d: OrderedDict = OrderedDict()
        self.bytes = 0

    def __len__(self):
        return len(self._d)

    def __iter__(self):
        return iter(self._d)

    def __contains__(self, key):
        return key in self._d

    def get(self, key, default=None):
        """조회 + 최근 사용으로 표시."""
        item = self._d.get(key)
        if item is None:
            return default
        self._d.move_to_end(key)
        return item[0]

    def peek(self, key, default=None):
        item = self._d.get(key)
        return default if item is None else item[0]

    def put(self, key, value, size_of=None):
        size = self.sizeof(size_of if size_of is not None else value)
        old = self._d.pop(key, None)
        if old is not None:
            self.bytes -= old[1]
        self._d[key] = (value, size)
        self.bytes += size
        while self.bytes > self.max_bytes and len(self._d) > 1:
            _, (_, s) = self._d.popitem(last=False)
            self.bytes -= s

    def pop(self, key):
        item = self._d.pop(key, None)
        if item is not None:
            self.bytes -= item[1]

    def clear(self):
        self._d.clear()
        self.bytes = 0
