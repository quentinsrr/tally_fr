import asyncio

from tally.api.runs import Runs


def test_follow_replays_then_waits_for_the_end() -> None:
    runs = Runs()
    run = runs.start(owner="ana", connection="c", thread="t", question="q", conversation_id=None)
    runs.emit(run, "step", {"n": 1})

    async def collect() -> list[str]:
        async def finish() -> None:
            await asyncio.sleep(0.05)
            runs.emit(run, "step", {"n": 2})
            runs.emit(run, "done", {"ok": True})

        task = asyncio.create_task(finish())
        seen = [event async for event, _ in runs.follow(run, poll=0.01)]
        await task
        return seen

    assert asyncio.run(collect()) == ["step", "step", "done"]
    assert run.done and runs.get(run.id, "ana") is run


def test_runs_are_private_to_their_owner() -> None:
    runs = Runs()
    run = runs.start(owner="ana", connection="c", thread="t", question="q", conversation_id=None)
    assert runs.get(run.id, "bob") is None
    assert runs.mine("bob") == [] and [r["id"] for r in runs.mine("ana")] == [run.id]
