"""The GPU queue in front of the model calls: slots per instance, arrival order, several cards, limits."""

from __future__ import annotations

import threading
import time

import pytest

from tally.llm.gpu_queue import GpuQueue, GpuQueueFullError, GpuWaitTimeoutError, listening

A, B = "http://gpu0:11434", "http://gpu1:11434"


def hold(queue: GpuQueue, hosts: list[str], release: threading.Event, log: list[str], name: str) -> threading.Thread:
    def run() -> None:
        with queue.slot("m", hosts) as call:
            log.append(f"{name}@{call.host}")
            release.wait(5)

    thread = threading.Thread(target=run)
    thread.start()
    return thread


def wait_for(predicate: object, timeout: float = 3.0) -> None:
    end = time.monotonic() + timeout
    while not predicate():  # type: ignore[operator]
        assert time.monotonic() < end, "timed out"
        time.sleep(0.01)


def test_one_slot_runs_calls_one_at_a_time_in_arrival_order() -> None:
    queue, log, release = GpuQueue(slots=1), [], threading.Event()
    first = hold(queue, [A], release, log, "q1")
    wait_for(lambda: log == ["q1@" + A])
    second = hold(queue, [A], release, log, "q2")
    wait_for(lambda: len(queue.state()["waiting"]) == 1)
    third = hold(queue, [A], release, log, "q3")
    wait_for(lambda: len(queue.state()["waiting"]) == 2)
    assert log == ["q1@" + A]
    release.set()
    for t in (first, second, third):
        t.join()
    assert log == [f"q1@{A}", f"q2@{A}", f"q3@{A}"]
    assert queue.state()["counts"] == {"ok": 3}


def test_two_cards_take_two_calls_and_prefer_the_first() -> None:
    queue, log, release = GpuQueue(slots=1), [], threading.Event()
    threads = [hold(queue, [A, B], release, log, "q1")]
    wait_for(lambda: len(log) == 1)
    threads.append(hold(queue, [A, B], release, log, "q2"))
    wait_for(lambda: len(log) == 2)
    assert log == [f"q1@{A}", f"q2@{B}"]
    release.set()
    for t in threads:
        t.join()


def test_full_queue_refuses_and_long_wait_gives_up() -> None:
    queue, log, release = GpuQueue(slots=1, max_waiting=1, max_wait_seconds=0.3), [], threading.Event()
    running = hold(queue, [A], release, log, "q1")
    wait_for(lambda: len(log) == 1)
    errors: list[Exception] = []

    def waiter() -> None:
        try:
            with queue.slot("m", [A]):
                pass
        except GpuWaitTimeoutError as exc:
            errors.append(exc)

    waiting = threading.Thread(target=waiter)
    waiting.start()
    wait_for(lambda: len(queue.state()["waiting"]) == 1)
    with pytest.raises(GpuQueueFullError), queue.slot("m", [A]):
        pass
    waiting.join()
    assert len(errors) == 1
    release.set()
    running.join()
    assert queue.state()["counts"] == {"refused": 1, "timeout": 1, "ok": 1}


def test_listener_hears_the_position_and_memory_errors_are_classified() -> None:
    queue, log, release = GpuQueue(slots=1), [], threading.Event()
    running = hold(queue, [A], release, log, "q1")
    wait_for(lambda: len(log) == 1)
    positions: list[int] = []

    def waiter() -> None:
        with listening(positions.append), queue.slot("m", [A]) as call:
            call.note("error", "CUDA error: out of memory")

    thread = threading.Thread(target=waiter)
    thread.start()
    wait_for(lambda: positions == [1])
    release.set()
    thread.join()
    running.join()
    assert queue.state()["history"][0]["status"] == "memory"


def test_stats_give_wait_and_run_times_of_the_recent_calls() -> None:
    queue = GpuQueue(slots=1)
    assert queue.stats()["calls"] == 0 and queue.stats()["wait_p50_s"] is None
    for _ in range(3):
        with queue.slot("m", ["h"]):
            pass
    stats = queue.stats()
    assert stats["calls"] == 3 and stats["run_p95_s"] is not None and stats["waiting"] == 0
