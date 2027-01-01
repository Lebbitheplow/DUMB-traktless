"""A single-file executor whose urgent jobs do not wait behind the backlog.

Riven scrapes one item at a time and its scrape backlog can be many hours long.
Urgent jobs take every second slot, so neither side can starve the other.
"""

from collections import deque
from concurrent.futures import Future, ThreadPoolExecutor
from threading import Lock
from typing import Any, Callable, Optional


class LanedExecutor(ThreadPoolExecutor):
    def __init__(self, thread_name_prefix: str = "") -> None:
        super().__init__(max_workers=1, thread_name_prefix=thread_name_prefix)
        self._lanes: dict[bool, deque] = {True: deque(), False: deque()}
        self._lanes_lock = Lock()
        self._last_was_urgent = False

    def submit(self, fn: Callable, /, *args: Any, **kwargs: Any) -> Future:
        return self._enqueue(False, fn, args, kwargs)

    def submit_urgent(self, fn: Callable, /, *args: Any, **kwargs: Any) -> Future:
        return self._enqueue(True, fn, args, kwargs)

    def _enqueue(self, urgent: bool, fn: Callable, args: tuple, kwargs: dict) -> Future:
        future: Future = Future()
        job = (future, fn, args, kwargs)
        with self._lanes_lock:
            self._lanes[urgent].append(job)
            try:
                super().submit(self._run_next)
            except RuntimeError:  # Shut down: nothing will ever run this job.
                self._lanes[urgent].pop()
                raise
        return future

    def _take(self) -> Optional[tuple]:
        with self._lanes_lock:
            while any(self._lanes.values()):
                urgent = not self._last_was_urgent
                if not self._lanes[urgent]:
                    urgent = not urgent
                job = self._lanes[urgent].popleft()
                if job[0].set_running_or_notify_cancel():
                    self._last_was_urgent = urgent
                    return job
        return None  # Cancelled jobs were skipped, so there are spare slots.

    def _run_next(self) -> None:
        job = self._take()
        if job is None:
            return
        future, fn, args, kwargs = job
        try:
            result = fn(*args, **kwargs)
        except BaseException as error:
            future.set_exception(error)
        else:
            future.set_result(result)
