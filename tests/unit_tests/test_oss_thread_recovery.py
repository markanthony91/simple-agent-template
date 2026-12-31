"""The chat owner check must distinguish outages from a missing conversation."""

import asyncio
from contextlib import nullcontext
from uuid import uuid4

import httpx
import psycopg
import pytest

from simple_agent import oss_runtime


@pytest.mark.parametrize(
    "failure", [psycopg.errors.AdminShutdown, psycopg.OperationalError]
)
def test_thread_read_recovers_without_retry(monkeypatch, failure):
    key = uuid4().hex
    monkeypatch.setenv("OSS_RUNTIME_API_TOKEN", key)
    monkeypatch.setattr(oss_runtime, "_db", lambda: nullcontext(None))
    thread_id = str(uuid4())
    calls = []

    def read(_db, identifier):
        calls.append(identifier)
        if len(calls) == 1:
            raise failure("sensitive database detail")
        return {"thread_id": identifier} if identifier == thread_id else None

    monkeypatch.setattr(oss_runtime, "_thread", read)

    async def check():
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=oss_runtime.app),
            base_url="http://test",
        ) as client:
            route = f"/threads/{thread_id}"
            assert (await client.get(route)).status_code == 401
            client.headers["X-Api-Key"] = key
            down = await client.get(route)
            assert down.status_code == 503
            assert down.json() == {"detail": "dependency_unavailable"}
            assert calls == [thread_id]
            assert (await client.get(route)).json() == {"thread_id": thread_id}
            assert (await client.get(f"/threads/{uuid4()}")).status_code == 404

    asyncio.run(check())
