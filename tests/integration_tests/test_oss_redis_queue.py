"""Opt-in check against disposable PostgreSQL and Redis instances."""

from concurrent.futures import ThreadPoolExecutor
import os
import threading
import time
from unittest.mock import Mock
from uuid import uuid4

import pytest
import redis
from langchain_core.messages import AIMessageChunk
from starlette.testclient import TestClient


def test_postgres_queue_recovers_without_redis_notifications(monkeypatch):
    database_url = os.getenv("OSS_REDIS_TEST_DATABASE_URL")
    if not database_url:
        pytest.skip("requires disposable PostgreSQL")
    for key, value in {
        "SESSION_BACKEND": "postgres",
        "SESSION_DATABASE_URL": database_url,
        "OSS_RUNTIME_API_TOKEN": uuid4().hex,
        "LANGGRAPH_STRICT_MSGPACK": "true",
    }.items():
        monkeypatch.setenv(key, value)
    from simple_agent import oss_runtime

    oss_runtime._setup()
    run_id, assistant = str(uuid4()), str(uuid4())
    client = Mock()
    for command in (client.lpush, client.brpop, client.publish):
        command.side_effect = redis.ConnectionError("synthetic Redis outage")
    result = {"messages": [{"type": "ai", "content": "durable run"}]}

    def output(*_args, **_kwargs):
        yield "values", result

    execute = Mock(side_effect=output)
    monkeypatch.setattr(oss_runtime, "_run", execute)
    oss_runtime._enqueue_run(run_id, assistant, {}, None, client)
    assert oss_runtime._run_row(run_id)["status"] == "queued"

    stop = threading.Event()
    worker = threading.Thread(
        target=oss_runtime._worker_loop, args=(stop, client, [assistant]), daemon=True
    )
    worker.start()
    try:
        deadline = time.monotonic() + 10
        while oss_runtime._run_row(run_id)["status"] != "succeeded":
            assert worker.is_alive() and time.monotonic() < deadline
            time.sleep(0.05)
        execute.assert_called_once()
        assert oss_runtime._run_row(run_id)["result"] == result
        assert client.brpop.called and client.publish.called
    finally:
        stop.set()
        worker.join(timeout=10)
        assert not worker.is_alive()


def test_redis_worker_and_stream(monkeypatch, tmp_path):
    database_url = os.getenv("OSS_REDIS_TEST_DATABASE_URL")
    redis_url = os.getenv("OSS_REDIS_TEST_URL")
    if not database_url or not redis_url:
        pytest.skip("set disposable OSS_REDIS_TEST_DATABASE_URL and OSS_REDIS_TEST_URL")

    monkeypatch.setenv("SESSION_BACKEND", "postgres")
    monkeypatch.setenv("SESSION_DATABASE_URL", database_url)
    monkeypatch.setenv("LANGGRAPH_STRICT_MSGPACK", "true")
    monkeypatch.setenv("OSS_RUNTIME_API_TOKEN", "synthetic-" + uuid4().hex)
    monkeypatch.setenv("OSS_RUNTIME_REDIS_ENABLED", "true")
    monkeypatch.setenv("OSS_RUNTIME_REDIS_URL", redis_url)
    monkeypatch.setenv("OSS_RUNTIME_REDIS_DB", "1")
    monkeypatch.setenv("OKF_DATA_ROOT", str(tmp_path / "okf"))
    monkeypatch.setenv("SIMULATOR_ROOT", str(tmp_path / "simulator"))
    monkeypatch.setenv("SESSION_ROOT", str(tmp_path / "sessions"))
    monkeypatch.setenv("TOOL_REGISTRY_ROOT", str(tmp_path / "tools"))

    from simple_agent import oss_runtime

    executed = []

    def fake_run(
        _assistant_id, input_value, _thread_id, stream=False, *, connection=None
    ):
        assert stream
        executed.append(input_value["message"])
        yield "messages", (AIMessageChunk(content="stre"), {})
        yield "messages", (AIMessageChunk(content="am"), {})
        yield (
            "values",
            {"messages": [{"type": "ai", "content": input_value["message"]}]},
        )

    monkeypatch.setattr(oss_runtime, "_run", fake_run)
    headers = {"X-Api-Key": os.environ["OSS_RUNTIME_API_TOKEN"]}
    with TestClient(oss_runtime.app) as client:
        assert client.get("/info").json()["idempotent_runs_wait"]
        target = "/threads/" + str(uuid4()) + "/runs/wait"
        keyed = {**headers, "Idempotency-Key": str(uuid4())}
        body = {"assistant_id": "synthetic", "input": {"message": "unique"}}
        with ThreadPoolExecutor(max_workers=4) as workers:
            replies = list(
                workers.map(
                    lambda _: client.post(target, json=body, headers=keyed), range(4)
                )
            )
        assert all(
            r.status_code == 200 and r.json() == replies[0].json() for r in replies
        )
        assert client.post(target, json=body, headers=keyed).json() == replies[0].json()
        assert executed.count("unique") == 1
        for url, changed in [
            (target, {**body, "input": {"message": "different"}}),
            (target, {**body, "assistant_id": "other"}),
            ("/threads/" + str(uuid4()) + "/runs/wait", body),
        ]:
            assert client.post(url, json=changed, headers=keyed).status_code == 409
        assert client.post("/runs/wait", json=body, headers=keyed).status_code == 400
        assert (
            client.post(
                target, json=body, headers={**headers, "Idempotency-Key": "invalid"}
            ).status_code
            == 400
        )
        response = client.post(
            "/runs/wait",
            json={"assistant_id": "synthetic", "input": {"message": "espera"}},
            headers=headers,
        )
        assert response.status_code == 200
        assert response.json()["messages"][0]["content"] == "espera"

        events = []
        with client.stream(
            "POST",
            "/threads/" + str(uuid4()) + "/runs/stream",
            json={
                "assistant_id": "synthetic",
                "input": {"message": "stream"},
                "stream_mode": ["messages-tuple", "values"],
            },
            headers=headers,
        ) as response:
            assert response.status_code == 200
            run_id = response.headers["x-run-id"]
            events = list(response.iter_lines())
        assert events.count("event: messages") == 2
        assert any("stream" in event for event in events)
        default_stream = client.post(
            "/threads/" + str(uuid4()) + "/runs/stream",
            json={"assistant_id": "synthetic", "input": {"message": "default"}},
            headers=headers,
        )
        assert default_stream.status_code == 200
        assert "event: messages" not in default_stream.text
        assert "event: values" in default_stream.text
        status = client.get(f"/runs/{run_id}", headers=headers)
        assert status.status_code == 200
        assert status.json()["status"] == "succeeded"

        started = threading.Event()
        release = threading.Event()

        def slow_run(
            _assistant_id, _input_value, _thread_id, stream=False, *, connection=None
        ):
            assert stream
            started.set()
            assert release.wait(10)
            yield "values", {"messages": [{"type": "ai", "content": "cancelar"}]}

        monkeypatch.setattr(oss_runtime, "_run", slow_run)
        cancelled_result = {}

        def submit_wait():
            cancelled_result["response"] = client.post(
                "/runs/wait",
                json={"assistant_id": "synthetic", "input": {"message": "cancelar"}},
                headers=headers,
            )

        submitter = threading.Thread(target=submit_wait)
        submitter.start()
        try:
            assert started.wait(5)
            with oss_runtime._db() as db:
                pending = db.execute(
                    """SELECT run_id::text,lease_expires_at FROM langgraph.oss_runs
                       WHERE status='running' ORDER BY created_at DESC LIMIT 1"""
                ).fetchone()
            assert pending
            deadline = time.monotonic() + 8
            while time.monotonic() < deadline:
                with oss_runtime._db() as db:
                    renewed = db.execute(
                        "SELECT lease_expires_at FROM langgraph.oss_runs WHERE run_id=%s",
                        (pending["run_id"],),
                    ).fetchone()["lease_expires_at"]
                if renewed > pending["lease_expires_at"]:
                    break
                time.sleep(0.1)
            assert renewed > pending["lease_expires_at"]
            cancellation = client.post(
                f"/runs/{pending['run_id']}/cancel", headers=headers
            )
            assert cancellation.status_code == 200
        finally:
            release.set()
            submitter.join(timeout=5)
        assert cancelled_result["response"].status_code == 409
        assert (
            client.get(f"/runs/{pending['run_id']}", headers=headers).json()["status"]
            == "cancelled"
        )

    unexpected_calls = []

    def must_not_replay(*args, **kwargs):
        unexpected_calls.append((args, kwargs))
        yield {}

    monkeypatch.setattr(oss_runtime, "_run", must_not_replay)
    orphan_id = str(uuid4())
    with oss_runtime._db() as db:
        db.execute(
            """INSERT INTO langgraph.oss_runs
               (run_id,assistant_id,input,status,lease_expires_at)
               VALUES (%s,'synthetic','{}','running',now() + interval '1 minute')""",
            (orphan_id,),
        )
    assert oss_runtime._expire_runs() == []
    with oss_runtime._db() as db:
        db.execute(
            """UPDATE langgraph.oss_runs SET lease_expires_at=now() - interval '1 second'
               WHERE run_id=%s""",
            (orphan_id,),
        )
    # A new worker must settle the orphan without replaying its input.
    with TestClient(oss_runtime.app) as recovered:
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            orphan = recovered.get(f"/runs/{orphan_id}", headers=headers).json()
            if orphan["status"] == "failed":
                break
            time.sleep(0.1)
        assert orphan["status"] == "failed"
        assert orphan["error_code"] == "worker_lost"
        assert unexpected_calls == []

    # The integration uses database 1 and never writes the login/OTP database 0.
    default_database = redis.Redis.from_url(redis_url)
    assert default_database.dbsize() == 0
