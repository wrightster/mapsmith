"""Tiny in-memory pub/sub for SSE.

Single process, single user. Each /events client gets a Queue keyed by project
id; route handlers call hub.publish(pid, name, data) to fan a message out to all
subscribers for that project.

Thread-safe: subscribe/unsubscribe/publish all hold the same lock briefly,
and per-queue dequeue blocks outside the lock. queue.Full is silently dropped
so a slow client can't wedge the publisher.
"""
from __future__ import annotations

import queue
import threading
from dataclasses import dataclass
from typing import Any


@dataclass
class Event:
    name: str               # SSE event name (e.g. "updated", "hello")
    data: Any               # JSON-serializable payload


class Hub:
    def __init__(self, *, max_queue: int = 64) -> None:
        self._lock = threading.Lock()
        self._subs: dict[str, list[queue.Queue[Event]]] = {}
        self._max = max_queue

    def subscribe(self, pid: str) -> queue.Queue[Event]:
        q: queue.Queue[Event] = queue.Queue(maxsize=self._max)
        with self._lock:
            self._subs.setdefault(pid, []).append(q)
        return q

    def unsubscribe(self, pid: str, q: queue.Queue[Event]) -> None:
        with self._lock:
            qs = self._subs.get(pid)
            if not qs:
                return
            try:
                qs.remove(q)
            except ValueError:
                pass
            if not qs:
                self._subs.pop(pid, None)

    def publish(self, pid: str, name: str, data: Any = None) -> None:
        evt = Event(name=name, data=data)
        with self._lock:
            qs = list(self._subs.get(pid, ()))
        for q in qs:
            try:
                q.put_nowait(evt)
            except queue.Full:
                # Slow client — drop the event rather than block the publisher.
                pass

    def subscriber_count(self, pid: str) -> int:
        with self._lock:
            return len(self._subs.get(pid, ()))
