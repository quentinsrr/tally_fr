"""One queue in front of every call to Ollama, shared by all the databases of the process.

Several users asking at once, an evaluation run and the conversation titles all call the model. Without
coordination the calls pile up on the graphics card: contexts allocated twice, the model unloaded and reloaded, at
worst an "out of memory" that fails a question. The queue lets ``TALLY_GPU_SLOTS`` calls run at once **per Ollama
instance**; the others wait, first come first served:

- a request arriving while ``TALLY_GPU_MAX_WAITING`` already wait is refused at once (:class:`GpuQueueFullError`);
- a request waiting more than ``TALLY_GPU_MAX_WAIT_SECONDS`` is dropped (:class:`GpuWaitTimeoutError`);
- the last calls are kept (model, wait, duration, status) for the settings screen.

**Several graphics cards**: ``TALLY_OLLAMA_HOSTS`` lists the Ollama instances, one per card (e.g.
``http://127.0.0.1:11434,http://127.0.0.1:11435``). Each call names the instances it may use; it takes a free slot
on the first of them that has one, so the calls of one question stay on the same instance while it is free
(Ollama's prompt cache serves there). First come first served still holds, except that a request that cannot
start does not block a later one that can start on another instance.
Without the setting: one instance, ``TALLY_OLLAMA_BASE_URL``.

``TALLY_GPU_SLOTS=0`` removes the limit (calls are only measured): for vLLM, which batches requests itself.

While a request waits, the listener set with :func:`listening` is told its position (the agent streams it to the
browser: « 2 questions avant la vôtre »).

Adapted from MedFlow's GPU queue (one process, threads; ``threading.Condition`` keeps the arrival order).
"""

from __future__ import annotations

import itertools
import threading
import time
from collections import deque
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import asdict, dataclass, field
from typing import Any

from tally.llm.base import LLMError
from tally.logging_config import get_logger

log = get_logger(__name__)

WAITING, RUNNING, OK, ERROR, MEMORY, REFUSED, TIMEOUT = (
    "waiting",
    "running",
    "ok",
    "error",
    "memory",
    "refused",
    "timeout",
)
OUT_OF_MEMORY_SIGNS = (
    "out of memory",
    "cudamalloc",
    "cuda error",
    "insufficient memory",
    "requires more system memory",
    "failed to allocate",
)
"""Fragments of Ollama (llama.cpp, CUDA, Vulkan) errors that mean the model did not fit in memory."""

PositionListener = Callable[[int], None]
_listener: ContextVar[PositionListener | None] = ContextVar("gpu_queue_listener", default=None)
_stop: ContextVar[threading.Event | None] = ContextVar("gpu_queue_stop", default=None)


class Cancelled(Exception):  # noqa: N818 - reads as the state of the question
    """The asker stopped the question: it leaves the queue, or ends at its next step."""


class GpuQueueBusyError(LLMError):
    """The call did not run: the queue is saturated."""


class GpuQueueFullError(GpuQueueBusyError):
    """Too many requests are already waiting."""


class GpuWaitTimeoutError(GpuQueueBusyError):
    """No slot was freed in time."""


def is_out_of_memory(message: str | None) -> bool:
    """Tell whether an Ollama error means the model did not fit in memory.

    Args:
        message: The error message.

    Returns:
        True for an out-of-memory error.
    """
    text = (message or "").lower()
    return any(sign in text for sign in OUT_OF_MEMORY_SIGNS)


@dataclass
class GpuCall:
    """One call to the model, from the request to the end of its run."""

    id: int
    model: str
    candidates: list[str] = field(default_factory=list)
    """Instances the call may run on; ``host`` is the one it got."""
    host: str = ""
    requested_at: float = field(default_factory=time.time)
    started_at: float | None = None
    ended_at: float | None = None
    status: str = WAITING
    error: str = ""

    def note(self, status: str, error: str = "") -> None:
        """Record the outcome (an out-of-memory error gets the ``memory`` status).

        Args:
            status: ``ok`` or ``error``.
            error: The error message.
        """
        self.status = MEMORY if status != OK and is_out_of_memory(error) else status
        self.error = error[:300]

    @property
    def wait_s(self) -> float:
        """Seconds spent in the queue (until now while it still waits)."""
        return round((self.started_at or self.ended_at or time.time()) - self.requested_at, 2)

    @property
    def run_s(self) -> float | None:
        """Seconds of run (until now while it runs), None when it never started."""
        return None if self.started_at is None else round((self.ended_at or time.time()) - self.started_at, 2)

    def to_dict(self) -> dict[str, Any]:
        """Return the call as a JSON-ready dict."""
        return {**asdict(self), "wait_s": self.wait_s, "run_s": self.run_s}


class GpuQueue:
    """Bounded first-come-first-served queue in front of the model calls, shared between threads.

    Args:
        slots: Calls run at once per instance (0 = no limit).
        max_waiting: Waiting requests beyond which a new one is refused.
        max_wait_seconds: Wait beyond which a request is dropped.
        history: Finished calls kept.
    """

    def __init__(
        self,
        *,
        slots: int = 1,
        max_waiting: int = 50,
        max_wait_seconds: float = 900.0,
        history: int = 200,
    ) -> None:
        self.hosts: list[str] = []
        """Every instance seen, in order (for the settings screen)."""
        self.slots = slots
        self.max_waiting = max_waiting
        self.max_wait_seconds = max_wait_seconds
        self._condition = threading.Condition()
        self._waiting: deque[GpuCall] = deque()
        self._running: list[GpuCall] = []
        self._history: deque[GpuCall] = deque(maxlen=history)
        self._counts: dict[str, int] = {}
        self._ids = itertools.count(1)

    def configure(
        self,
        *,
        slots: int | None = None,
        max_waiting: int | None = None,
        max_wait_seconds: float | None = None,
    ) -> None:
        """Change the settings live; running calls go on, waiting ones are looked at again.

        Args:
            slots: Calls at once per instance.
            max_waiting: Waiting requests limit.
            max_wait_seconds: Wait limit.
        """
        with self._condition:
            self.slots = self.slots if slots is None else slots
            self.max_waiting = self.max_waiting if max_waiting is None else max_waiting
            self.max_wait_seconds = self.max_wait_seconds if max_wait_seconds is None else max_wait_seconds
            self._condition.notify_all()

    def _free_host(self, call: GpuCall) -> str | None:
        """Simulate the attribution in arrival order: the host this call would get now, or None."""
        capacity = 10**9 if self.slots <= 0 else self.slots
        free = dict.fromkeys(self.hosts, capacity)
        for running in self._running:
            free[running.host] -= 1
        for request in self._waiting:
            host = next((h for h in request.candidates if free[h] > 0), None)
            if request is call:
                return host
            if host is not None:
                free[host] -= 1
        return None

    def _finish(self, call: GpuCall) -> None:
        call.ended_at = time.time()
        self._history.append(call)
        self._counts[call.status] = self._counts.get(call.status, 0) + 1
        self._condition.notify_all()

    def position(self, call: GpuCall) -> int:
        """Rank of a waiting call (1 = next to start), 0 when it does not wait."""
        with self._condition:
            return next((rank for rank, c in enumerate(self._waiting, 1) if c is call), 0)

    @contextmanager
    def slot(self, model: str, hosts: list[str]) -> Iterator[GpuCall]:
        """Wait for a free slot, hold it during the ``with`` block, then free it.

        Args:
            model: The model called (for the history).
            hosts: Instances the call may run on, preferred first (one per graphics card).

        Yields:
            The call: send the request to ``call.host``; record a failure with :meth:`GpuCall.note` (an exception
            raised in the block is recorded as an error).

        Raises:
            GpuQueueFullError: ``max_waiting`` requests already wait.
            GpuWaitTimeoutError: No slot was freed in ``max_wait_seconds``.
        """
        listener, stop = _listener.get(), _stop.get()
        with self._condition:
            call = GpuCall(id=next(self._ids), model=model, candidates=list(hosts))
            self.hosts.extend(h for h in hosts if h not in self.hosts)
            if len(self._waiting) >= self.max_waiting:
                call.status, call.error = REFUSED, f"{len(self._waiting)} requests already wait (TALLY_GPU_MAX_WAITING)"
                self._finish(call)
                raise GpuQueueFullError(f"the model is saturated: {call.error}")
            self._waiting.append(call)
            deadline = time.monotonic() + self.max_wait_seconds
            told = 0
            try:
                while (host := self._free_host(call)) is None:
                    rank = next(r for r, c in enumerate(self._waiting, 1) if c is call)
                    if listener is not None and rank != told:
                        told = rank
                        listener(rank)
                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        call.status = TIMEOUT
                        call.error = f"no slot freed in {self.max_wait_seconds:.0f} s (TALLY_GPU_MAX_WAIT_SECONDS)"
                        raise GpuWaitTimeoutError(f"the model is saturated: {call.error}")
                    if stop is not None and stop.is_set():
                        raise Cancelled("stopped while waiting for the model")
                    self._condition.wait(remaining if stop is None else min(remaining, 0.5))
            except BaseException as exc:  # dropped or interrupted: never block the next ones
                self._waiting.remove(call)
                if call.status == WAITING:
                    call.status, call.error = ERROR, f"wait interrupted: {exc!r}"
                self._finish(call)
                raise
            self._waiting.remove(call)
            call.host, call.started_at, call.status = host, time.time(), RUNNING
            self._running.append(call)
            self._condition.notify_all()  # the next request may start if a slot is left
        try:
            yield call
            if call.status == RUNNING:
                call.status = OK
        except BaseException as exc:
            if call.status in (RUNNING, OK):
                call.note(ERROR, str(exc))
            raise
        finally:
            with self._condition:
                self._running.remove(call)
                self._finish(call)
            if call.status == MEMORY:
                log.error("gpu.out_of_memory", model=call.model, host=call.host, error=call.error)

    def state(self) -> dict[str, Any]:
        """Snapshot of the queue for the settings screen.

        Returns:
            Settings, per-host load, running and waiting calls, recent history (newest first) and counts by status.
        """
        with self._condition:
            load = dict.fromkeys(self.hosts, 0)
            for running in self._running:
                load[running.host] = load.get(running.host, 0) + 1
            return {
                "slots": self.slots,
                "max_waiting": self.max_waiting,
                "max_wait_seconds": self.max_wait_seconds,
                "hosts": [{"host": h, "running": n} for h, n in load.items()],
                "running": [c.to_dict() for c in self._running],
                "waiting": [c.to_dict() for c in self._waiting],
                "history": [c.to_dict() for c in reversed(self._history)][:50],
                "counts": dict(self._counts),
            }

    def stats(self) -> dict[str, Any]:
        """Wait and run times of the calls kept in the history (since the start of the process), for monitoring.

        Returns:
            Number of calls, median and 95th percentile of the wait and of the run (seconds), counts by status,
            and what waits or runs now.
        """
        with self._condition:
            calls = [c for c in self._history if c.status != REFUSED]
            waits = sorted(c.wait_s for c in calls)
            runs = sorted(c.run_s for c in calls if c.run_s is not None)
            return {
                "calls": len(calls),
                "wait_p50_s": _rank(waits, 0.5),
                "wait_p95_s": _rank(waits, 0.95),
                "run_p50_s": _rank(runs, 0.5),
                "run_p95_s": _rank(runs, 0.95),
                "counts": dict(self._counts),
                "running": len(self._running),
                "waiting": len(self._waiting),
                "slots": self.slots,
            }


def _rank(ordered: list[float], share: float) -> float | None:
    """Nearest-rank percentile of sorted values, rounded to the tenth of a second."""
    if not ordered:
        return None
    return round(ordered[min(len(ordered) - 1, max(0, round(share * len(ordered) + 0.5) - 1))], 1)


_queue: GpuQueue | None = None
_create = threading.Lock()


def gpu_queue() -> GpuQueue:
    """Return the queue of the process."""
    global _queue
    if _queue is None:
        with _create:
            if _queue is None:
                _queue = GpuQueue()
    return _queue


@contextmanager
def stoppable(stop: threading.Event) -> Iterator[None]:
    """Leave the queue when ``stop`` is set, for the calls made inside the block (:class:`Cancelled`).

    Args:
        stop: Set by the asker to stop the question.

    Yields:
        Nothing.
    """
    token = _stop.set(stop)
    try:
        yield
    finally:
        _stop.reset(token)


@contextmanager
def listening(listener: PositionListener | None) -> Iterator[None]:
    """Tell ``listener`` the queue position of the calls made inside the block, while they wait.

    Args:
        listener: Called with the rank (1 = next) each time it changes.

    Yields:
        Nothing.
    """
    token = _listener.set(listener)
    try:
        yield
    finally:
        _listener.reset(token)
