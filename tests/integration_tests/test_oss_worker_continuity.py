"""Verify committed conversation state through actual OSS worker replacements."""

import asyncio
from collections import Counter
from contextlib import ExitStack
from http.server import ThreadingHTTPServer
import os
import secrets
import sys
import threading
from urllib.parse import urlsplit
from uuid import uuid4

import httpx
import psycopg
from psycopg.conninfo import conninfo_to_dict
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
from simple_agent.services.session_store import SessionStore
from simple_agent.services.tool_registry import ToolRegistry


def test_worker_handoff_preserves_pinned_history(tmp_path, monkeypatch):
    dsn = os.getenv("OSS_REDIS_TEST_DATABASE_URL")
    redis_url = os.getenv("OSS_REDIS_TEST_URL")
    if not dsn or not redis_url:
        pytest.skip("requires disposable PostgreSQL and Redis on loopback")
    pg = conninfo_to_dict(dsn)
    assert pg.get("host") == pg.get("hostaddr", "127.0.0.1") == "127.0.0.1"
    assert urlsplit(redis_url).hostname == "127.0.0.1"

    def roots(name):
        return {
            "OKF_DATA_ROOT": str(tmp_path / name / "okf"),
            "TOOL_REGISTRY_ROOT": str(tmp_path / name / "tools"),
            "SIMULATOR_ROOT": str(tmp_path / name / "simulator"),
        }

    for key, value in {
        **roots("owner"),
        "SESSION_BACKEND": "postgres",
        "SESSION_DATABASE_URL": dsn,
    }.items():
        monkeypatch.setenv(key, value)
    migrate()
    ToolRegistry().set_enabled("calculator", False)
    sessions = SessionStore()

    with ExitStack() as stack:
        model = ThreadingHTTPServer(("127.0.0.1", 0), Model)
        model.delay, model.gates, model.calls = 0.02, {}, Counter()
        threading.Thread(target=model.serve_forever, daemon=True).start()
        stack.callback(model.server_close)
        stack.callback(model.shutdown)
        env = {
            **os.environ,
            "LANGGRAPH_STRICT_MSGPACK": "true",
            "OSS_RUNTIME_REDIS_ENABLED": "true",
            "OSS_RUNTIME_REDIS_URL": redis_url,
            "OSS_RUNTIME_API_TOKEN": secrets.token_hex(24),
            "RUNTIME_REPLICA_STORAGE_TOKEN": secrets.token_hex(24),
            "OSS_RUNTIME_WORKERS": "1",
            "OSS_RUNTIME_DB_POOL_SIZE": "2",
            "SESSION_DATABASE_POOL_SIZE": "2",
            "LLM_BASE_URL": f"http://127.0.0.1:{model.server_port}/v1",
            "LLM_MODEL": "synthetic",
            "LLM_API_KEY": "local-only",
        }

        def boot(name, worker=False):
            port = free_port()
            url = f"http://127.0.0.1:{port}"
            config = {**env, **roots(name), "RAILWAY_SERVICE_ID": name}
            if worker:
                config.update(
                    OSS_RUNTIME_WORKER_ONLY="true",
                    RUNTIME_REPLICA_STORAGE_URL=owner,
                )
            process = start(
                stack,
                [
                    sys.executable,
                    "-m",
                    "uvicorn",
                    "simple_agent.oss_runtime:app",
                    "--port",
                    str(port),
                ],
                config,
                tmp_path / (name + ".log"),
            )
            wait_ready(lambda: httpx.get(url + "/info", timeout=2).is_success, process)
            return url, process

        owner, _ = boot("owner")

        async def exercise():
            async with httpx.AsyncClient(
                base_url=owner,
                headers={"X-Api-Key": env["OSS_RUNTIME_API_TOKEN"]},
                timeout=30,
            ) as client:
                assistants = [await provision(client, owner, i) for i in range(2)]
                threads = [uuid4(), uuid4()]
                paths = ["/threads/" + str(thread) for thread in threads]
                for thread, assistant in zip(threads, assistants, strict=True):
                    result = await client.post(
                        "/threads",
                        json={
                            "thread_id": str(thread),
                            "metadata": {
                                "assistant_id": assistant,
                                "channel": "web",
                            },
                        },
                    )
                    result.raise_for_status()

                assistant_url = "/assistants/" + assistants[0]
                first = (await client.get(assistant_url)).raise_for_status().json()
                scope = first["context"]["portfolio_context"]
                assert sessions.ensure_portfolio(
                    str(threads[0]), 9001, scope["tenant_id"]
                )
                with pytest.raises(ValueError, match="portfolio_scope_mismatch"):
                    sessions.ensure_portfolio(str(threads[0]), 9001, "other-tenant")

                async def submit(index, number, assistant=None):
                    tag = f"{threads[index].hex}-{number}"
                    return await client.post(
                        paths[index] + "/runs/wait",
                        json={
                            "assistant_id": assistant or assistants[index],
                            "input": {"messages": [{"type": "human", "content": tag}]},
                        },
                    )

                hold_tag = f"{threads[1].hex}-1"
                release = model.gates[hold_tag] = threading.Event()
                held = asyncio.create_task(submit(1, 1))
                try:
                    # Block only the owner's executor so the workers take these turns.
                    async with asyncio.timeout(10):
                        while not model.calls[hold_tag]:
                            assert not held.done()
                            await asyncio.sleep(0.02)
                    with psycopg.connect(dsn) as db:
                        assert db.execute(
                            """SELECT count(*) FROM pg_stat_activity
                               WHERE datname=current_database()
                                 AND state LIKE 'idle in transaction%'"""
                        ).fetchone() == (0,)

                    expected = []
                    for number, worker_name in enumerate(("a", "b", "b-restarted"), 1):
                        _, worker = boot(worker_name, worker=True)
                        tag = f"{threads[0].hex}-{number}"
                        expected.extend([tag, f"{MARKERS[0]} {tag}"])
                        messages = (
                            (await submit(0, number))
                            .raise_for_status()
                            .json()["messages"]
                        )
                        assert [m["content"] for m in messages] == expected
                        persisted = (
                            await client.get(paths[0] + "/state")
                        ).raise_for_status()
                        assert [
                            m["content"] for m in persisted.json()["values"]["messages"]
                        ] == expected
                        if number == 1:
                            updated = await client.patch(
                                assistant_url,
                                json={
                                    "context": {
                                        **first["context"],
                                        "system_prompt": MARKERS[1],
                                    },
                                    "expected_version": first["version"],
                                },
                            )
                            assert (
                                updated.raise_for_status().json()["version"]
                                == first["version"] + 1
                            )
                            stale = await client.patch(
                                assistant_url,
                                json={
                                    "name": "stale",
                                    "expected_version": first["version"],
                                },
                            )
                            assert stale.status_code == 409
                            assert stale.json()["detail"] == "version_conflict"
                        if number == 3:
                            foreign = await submit(0, 4, assistant=assistants[1])
                            assert foreign.status_code == 409
                            assert model.calls[f"{threads[0].hex}-4"] == 0
                            after = (
                                await client.get(paths[0] + "/state")
                            ).raise_for_status()
                            assert (
                                after.json()["checkpoint"]
                                == persisted.json()["checkpoint"]
                            )
                        worker.terminate()
                        worker.wait(timeout=15)
                finally:
                    release.set()
                    (await held).raise_for_status()

                with psycopg.connect(dsn) as db:
                    assert db.execute(
                        """SELECT executor_service,status FROM langgraph.oss_runs
                           WHERE thread_id=%s ORDER BY admission_seq""",
                        (threads[0],),
                    ).fetchall() == [
                        ("a", "succeeded"),
                        ("b", "succeeded"),
                        ("b-restarted", "succeeded"),
                        ("b-restarted", "failed"),
                    ]
                    assert db.execute(
                        """SELECT tenant_id,portfolio_id FROM runtime.sessions
                           WHERE id=%s""",
                        (str(threads[0]),),
                    ).fetchone() == (scope["tenant_id"], "9001")

        asyncio.run(exercise())
