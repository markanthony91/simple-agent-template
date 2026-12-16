import asyncio
import json
from time import monotonic

import pytest
from redis.exceptions import ConnectionError as RedisConnectionError

from simple_agent import oss_runtime as rt


class Subscription:
    def __init__(self, *events, fail_subscribe=False):
        self.events = asyncio.Queue()
        self.fail_subscribe = fail_subscribe
        self.closed = False
        for event in events:
            self.events.put_nowait(event)

    def pubsub(self):
        return self

    async def __aenter__(self):
        return self

    async def __aexit__(self, *args):
        self.closed = True

    async def subscribe(self, channel):
        assert channel == rt._run_channel("synthetic")
        if self.fail_subscribe:
            raise RedisConnectionError("subscriber unavailable")

    async def get_message(self, timeout):
        try:
            value = await asyncio.wait_for(self.events.get(), timeout)
        except TimeoutError:
            return None
        if isinstance(value, Exception):
            raise value
        return value


ACK = {"type": "subscribe"}
DONE = {
    "type": "message",
    "data": json.dumps({"kind": "succeeded", "value": "untrusted-event-result"}),
}
FINISHED = {"status": "succeeded", "result": "committed"}


@pytest.mark.anyio
async def test_completion_before_subscription_reads_durable_state(monkeypatch):
    sub = Subscription(ACK)
    monkeypatch.setattr(rt, "_run_row", lambda _: FINISHED)
    assert (
        await rt._wait_for_terminal_run("synthetic", monotonic() + 2, sub) == FINISHED
    )
    assert sub.closed


@pytest.mark.anyio
@pytest.mark.parametrize(
    "events", [[ACK, DONE], [ACK], [ACK, RedisConnectionError("lost")]]
)
async def test_final_row_wins_with_notification_loss_or_disconnect(monkeypatch, events):
    # The read after subscribe happens before completion. No event payload can
    # masquerade as a durable result.
    sub = Subscription(*events)
    reads = iter([{"status": "running"}, FINISHED])
    monkeypatch.setattr(rt, "_run_row", lambda _: next(reads))
    assert (
        await rt._wait_for_terminal_run("synthetic", monotonic() + 2, sub) == FINISHED
    )
    assert sub.closed


@pytest.mark.anyio
async def test_early_event_does_not_complete_uncommitted_run(monkeypatch):
    sub = Subscription(ACK, DONE, DONE)
    reads = iter([{"status": "running"}, {"status": "running"}, {"status": "failed"}])
    monkeypatch.setattr(rt, "_run_row", lambda _: next(reads))
    assert await rt._wait_for_terminal_run("synthetic", monotonic() + 2, sub) == {
        "status": "failed"
    }


@pytest.mark.anyio
async def test_pool_exhaustion_keeps_previous_polling_and_deadline(monkeypatch):
    sub = Subscription(fail_subscribe=True)
    monkeypatch.setattr(rt, "_run_row", lambda _: {"status": "running"})
    assert await rt._wait_for_terminal_run("synthetic", monotonic() + 0.04, sub) is None
    assert sub.closed


@pytest.mark.anyio
async def test_deadline_before_subscription_ack_releases_connection(monkeypatch):
    sub = Subscription()
    monkeypatch.setattr(
        rt, "_run_row", lambda _: pytest.fail("late SQL after deadline")
    )
    assert await rt._wait_for_terminal_run("synthetic", monotonic() + 0.02, sub) is None
    assert sub.closed
