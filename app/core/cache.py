"""輕量級執行緒安全 TTL 快取（專供靜態目錄、會員短期驗證與相容性唯讀運算使用）。"""
from __future__ import annotations

import asyncio
import threading
import time
from collections import OrderedDict
from collections.abc import Awaitable, Callable
from typing import Any
from weakref import WeakKeyDictionary


class TTLCache:
    """Thread-safe bounded in-memory TTL cache."""

    def __init__(self, ttl_sec: float, maxsize: int = 2048) -> None:
        self.ttl_sec = ttl_sec
        self.maxsize = maxsize
        self._data: OrderedDict[Any, tuple[float, Any]] = OrderedDict()
        self._lock = threading.Lock()

    def get(self, key: Any) -> Any:
        now = time.monotonic()
        with self._lock:
            entry = self._data.get(key)
            if entry is None:
                return None
            expires_at, value = entry
            if expires_at <= now:
                self._data.pop(key, None)
                return None
            self._data.move_to_end(key)
            return value

    def set(self, key: Any, value: Any) -> None:
        now = time.monotonic()
        expires_at = now + self.ttl_sec
        with self._lock:
            if key in self._data:
                self._data.move_to_end(key)
            self._data[key] = (expires_at, value)
            if len(self._data) > self.maxsize:
                expired = [k for k, (exp, _) in self._data.items() if exp <= now]
                for k in expired:
                    self._data.pop(k, None)
                while len(self._data) > self.maxsize:
                    self._data.popitem(last=False)

    def invalidate(self, key: Any) -> None:
        with self._lock:
            self._data.pop(key, None)

    def invalidate_where(self, predicate: Callable[[Any], bool]) -> None:
        with self._lock:
            victim_keys = [k for k in self._data if predicate(k)]
            for k in victim_keys:
                self._data.pop(k, None)

    def clear(self) -> None:
        with self._lock:
            self._data.clear()


class AsyncSingleFlight:
    """Coalesce concurrent async cache-miss fills per running event loop."""

    def __init__(self) -> None:
        self._loops: WeakKeyDictionary[asyncio.AbstractEventLoop, dict[Any, asyncio.Future[Any]]] = (
            WeakKeyDictionary()
        )

    async def do(self, key: Any, loader: Callable[[], Awaitable[Any]]) -> Any:
        loop = asyncio.get_running_loop()
        inflight = self._loops.get(loop)
        if inflight is None:
            inflight = {}
            self._loops[loop] = inflight

        existing = inflight.get(key)
        if existing is not None:
            return await asyncio.shield(existing)

        fut: asyncio.Future[Any] = loop.create_future()
        inflight[key] = fut
        try:
            result = await loader()
        except BaseException as exc:
            if inflight.get(key) is fut:
                inflight.pop(key, None)
            if not fut.done():
                if isinstance(exc, asyncio.CancelledError):
                    fut.cancel()
                else:
                    fut.set_exception(exc)
            if not fut.cancelled():
                _ = fut.exception()
            raise
        else:
            if inflight.get(key) is fut:
                inflight.pop(key, None)
            if not fut.done():
                fut.set_result(result)
            return result
