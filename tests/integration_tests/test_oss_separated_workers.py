"""Real API, two private workers and PostgreSQL-backed admission and drain."""

import asyncio
from collections import Counter
from contextlib import ExitStack
from http.server import ThreadingHTTPServer
import os
import secrets
import socket
import sys
import threading
from urllib.parse import urlsplit
from uuid import uuid4

import httpx
import psycopg
from psycopg.conninfo import conninfo_to_dict
from psycopg.types.json import Jsonb
import pytest

from scripts.apply_postgres_migrations import main as migrate
from scripts.benchmark_oss_capacity import (
    MARKERS,
    Model,
    free_port,
    provision,
    start,
    wait_ready,
)
from simple_agent.services.tool_registry import ToolRegistry


def test_admission_two_workers_scope_limit_and_drain(tmp_path, monkeypatch):
    dsn = os.getenv("OSS_REDIS_TEST_DATABASE_URL")
    redis_url = os.getenv("OSS_REDIS_TEST_URL")
    if not dsn or not redis_url:
        pytest.skip("requires disposable PostgreSQL and Redis on loopback")
    pg = conninfo_to_dict(dsn)
    assert pg.get("host") == pg.get("hostaddr", "127.0.0.1") == "127.0.0.1"
    assert urlsplit(redis_url).hostname == "127.0.0.1"

    def roots(name):
        return {
            key: str(tmp_path / name / directory)
            for key, directory in (
                ("OKF_DATA_ROOT", "okf"),
                ("TOOL_REGISTRY_ROOT", "tools"),
                ("SIMULATOR_ROOT", "simulator"),
                ("SESSION_ROOT", "sessions"),
            )
        }

    for key, value in {**roots("api"), "SESSION_DATABASE_URL": dsn}.items():
        monkeypatch.setenv(key, value)
    migrate()
    ToolRegistry().set_enabled("calculator", False)

    with ExitStack() as stack:
        model = ThreadingHTTPServer(("127.0.0.1", 0), Model)
        model.delay, model.gates, model.calls = 0.02, {}, Counter()
        threading.Thread(target=model.serve_forever, daemon=True).start()
        stack.callback(model.server_close)
        stack.callback(model.shutdown)
        env = {
            **os.environ,
            "SESSION_BACKEND": "postgres",
            "LANGGRAPH_STRICT_MSGPACK": "true",
            "OSS_RUNTIME_REDIS_ENABLED": "true",
            "OSS_RUNTIME_REDIS_URL": redis_url,
            "OSS_RUNTIME_API_TOKEN": secrets.token_hex(24),
            "RUNTIME_REPLICA_STORAGE_TOKEN": secrets.token_hex(24),
            "OSS_RUNTIME_SEPARATE_CHAT_WORKERS": "true",
            "OSS_RUNTIME_FAIR_QUEUE_ENABLED": "true",
            "OSS_RUNTIME_CHAT_SCOPE_CONCURRENCY": "1",
            "OSS_RUNTIME_DB_POOL_SIZE": "3",
            "SESSION_DATABASE_POOL_SIZE": "2",
            "LLM_BASE_URL": f"http://127.0.0.1:{model.server_port}/v1",
            "LLM_MODEL": "synthetic",
            "LLM_API_KEY": "local-only",
        }

        def boot(name, slots=1, origin="", drain=15):
            port = free_port()
            url = f"http://127.0.0.1:{port}"
            process = start(
                stack,
                [
                    sys.executable,
                    "-m",
                    "simple_agent.serve_oss",
                    "--port",
                    str(port),
                    "--no-access-log",
                ],
                {
                    **env,
                    **roots(name),
                    "RAILWAY_SERVICE_ID": name,
                    "OSS_RUNTIME_WORKER_ONLY": "true" if origin else "false",
                    "RUNTIME_REPLICA_STORAGE_URL": origin,
                    "OSS_RUNTIME_WORKERS": str(slots),
                    "OSS_RUNTIME_WORKER_DRAIN_SECONDS": str(drain),
                },
                tmp_path / (name + ".log"),
            )
            wait_ready(lambda: httpx.get(url + "/info", timeout=2).is_success, process)
            return url, process, port

        owner, _, _ = boot("separated-api")

        async def wait_for(check):
            async with asyncio.timeout(15):
                while not await check():
                    await asyncio.sleep(0.04)

        async def exercise():
            async with (
                httpx.AsyncClient(
                    base_url=owner,
                    headers={"X-Api-Key": env["OSS_RUNTIME_API_TOKEN"]},
                    timeout=10,
                ) as client,
                await psycopg.AsyncConnection.connect(dsn, autocommit=True) as db,
            ):
                api_info = (await client.get("/info")).raise_for_status().json()
                assert api_info["role"] == "api" and not api_info["chat_execution"]
                assert (await client.get("/livez")).status_code == 200
                assistants = [await provision(client, owner, i) for i in range(2)]
                admin_id = str(uuid4())
                await db.execute(
                    """INSERT INTO langgraph.legacy_assistants
                       (assistant_id,graph_id,record,source_sha256,hostname)
                       VALUES (%s,'okf_admin',%s,'synthetic','test')""",
                    (
                        admin_id,
                        Jsonb(
                            {
                                "assistant_id": admin_id,
                                "graph_id": "okf_admin",
                                "version": 1,
                                "config": {},
                                "context": {},
                            }
                        ),
                    ),
                )
                admin = await client.post(
                    "/runs/wait",
                    json={
                        "assistant_id": admin_id,
                        "input": {"operation": "status"},
                    },
                )
                assert admin.raise_for_status().json()["error"] == ""

                async def new_thread(index):
                    thread = uuid4()
                    (
                        await client.post(
                            "/threads",
                            json={
                                "thread_id": str(thread),
                                "metadata": {"assistant_id": assistants[index]},
                            },
                        )
                    ).raise_for_status()
                    return thread

                def payload(thread, scope, number=1):
                    return {
                        "assistant_id": assistants[scope],
                        "input": {
                            "messages": [
                                {
                                    "type": "human",
                                    "content": f"{thread.hex}-{number}",
                                }
                            ]
                        },
                    }

                async def submit(thread, scope, number=1, key=None):
                    response = await client.post(
                        f"/threads/{thread}/runs",
                        json=payload(thread, scope, number),
                        headers={"Idempotency-Key": key or str(uuid4())},
                    )
                    assert response.status_code == 202
                    run_id = response.json()["run_id"]
                    assert response.headers["Location"] == f"/runs/{run_id}"
                    return run_id

                async def status(run_id):
                    response = await client.get(f"/runs/{run_id}")
                    return response.raise_for_status().json()

                async def reached(run_id, state):
                    return (await status(run_id))["status"] == state

                async def execution(run_id):
                    return await (
                        await db.execute(
                            "SELECT executor_service FROM langgraph.oss_runs WHERE run_id=%s",
                            (run_id,),
                        )
                    ).fetchone()

                def hold(thread):
                    event = model.gates[f"{thread.hex}-1"] = threading.Event()
                    return event

                thread_a, thread_next, thread_b = [
                    await new_thread(i) for i in (0, 0, 1)
                ]
                releases = [hold(thread_a), hold(thread_b)]
                try:
                    key = str(uuid4())
                    first = await submit(thread_a, 0, key=key)
                    assert await submit(thread_a, 0, key=key) == first
                    conflict = await client.post(
                        f"/threads/{thread_a}/runs",
                        json=payload(thread_a, 0, 2),
                        headers={"Idempotency-Key": key},
                    )
                    assert conflict.status_code == 409
                    assert conflict.json()["detail"] == "idempotency_conflict"
                    wrong_assistant = await client.post(
                        f"/threads/{thread_a}/runs", json=payload(thread_a, 1)
                    )
                    assert wrong_assistant.status_code == 409
                    assert await reached(first, "queued")
                    assert not model.calls

                    url_a, worker_a, port_a = await asyncio.to_thread(
                        boot, "pool-a", 1, owner
                    )
                    assert (await client.get(url_a + "/info")).json()[
                        "local_execution_slots"
                    ] == 1
                    assert (
                        await client.get(url_a + f"/runs/{first}")
                    ).status_code == 404
                    await wait_for(lambda: reached(first, "running"))

                    queued = await submit(thread_next, 0)
                    url_b, worker_b, _ = await asyncio.to_thread(
                        boot, "pool-b", 2, owner
                    )
                    assert (await client.get(url_b + "/info")).json()[
                        "local_execution_slots"
                    ] == 2
                    other = await submit(thread_b, 1)
                    await wait_for(lambda: reached(other, "running"))
                    assert await execution(first) == ("pool-a",)
                    assert await execution(other) == ("pool-b",)
                    assert await reached(queued, "queued")

                    worker_a.terminate()

                    async def closed_port():
                        with socket.socket() as probe:
                            return probe.connect_ex(("127.0.0.1", port_a)) != 0

                    await wait_for(closed_port)
                    assert worker_a.poll() is None
                    releases[0].set()
                    await asyncio.to_thread(worker_a.wait, 12)
                    await wait_for(lambda: reached(first, "succeeded"))
                    replay = await client.post(
                        f"/threads/{thread_a}/runs/wait",
                        json=payload(thread_a, 0),
                        headers={"Idempotency-Key": key},
                    )
                    assert (
                        replay.raise_for_status().json()
                        == (await status(first))["result"]
                    )
                    await wait_for(lambda: reached(queued, "succeeded"))
                    assert await execution(queued) == ("pool-b",)

                    releases[1].set()
                    await wait_for(lambda: reached(other, "succeeded"))
                    worker_b.terminate()
                    await asyncio.to_thread(worker_b.wait, 12)
                    _, restarted, _ = await asyncio.to_thread(
                        boot,
                        "pool-b-restarted",
                        1,
                        owner,
                        1,
                    )
                    follow = await submit(thread_a, 0, 2)
                    await wait_for(lambda: reached(follow, "succeeded"))
                    assert await execution(follow) == ("pool-b-restarted",)
                    data = (await status(follow))["result"]["messages"]
                    assert [m["content"] for m in data if m["type"] == "ai"] == [
                        f"{MARKERS[0]} {thread_a.hex}-1",
                        f"{MARKERS[0]} {thread_a.hex}-2",
                    ]
                    assert set(model.calls.values()) == {1}

                    abandoned = await new_thread(0)
                    releases.append(hold(abandoned))
                    lost = await submit(abandoned, 0)

                    async def model_started():
                        return model.calls[f"{abandoned.hex}-1"] == 1

                    await wait_for(model_started)
                    restarted.terminate()
                    await asyncio.to_thread(restarted.wait, 8)
                    assert await reached(lost, "running")
                    # Exercise the expiry rule without adding the full lease duration to the suite.
                    await db.execute(
                        """UPDATE langgraph.oss_runs SET lease_expires_at=now()-interval '1 minute'
                           WHERE run_id=%s""",
                        (lost,),
                    )
                    await wait_for(lambda: reached(lost, "failed"))
                    assert (await status(lost))["error_code"] == "worker_lost"
                    assert model.calls[f"{abandoned.hex}-1"] == 1
                finally:
                    for release in releases:
                        release.set()

        asyncio.run(exercise())
