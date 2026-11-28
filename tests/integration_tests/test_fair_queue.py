import os
from uuid import uuid4

import pytest
from psycopg.types.json import Jsonb


def test_contending_channels_and_wallets_borrow_idle_slots(monkeypatch):
    dsn = os.getenv("OSS_REDIS_TEST_DATABASE_URL")
    if not dsn:
        pytest.skip("requires disposable PostgreSQL")
    for k, v in dict(
        SESSION_DATABASE_URL=dsn,
        SESSION_BACKEND="postgres",
        OSS_RUNTIME_API_TOKEN="x" * 32,
        LANGGRAPH_STRICT_MSGPACK="true",
        OSS_RUNTIME_FAIR_QUEUE_ENABLED="true",
    ).items():
        monkeypatch.setenv(k, v)
    from simple_agent import oss_runtime as rt
    from unittest.mock import Mock

    rt._setup()
    scopes = [str(uuid4()) for _ in range(2)]
    queued = []

    def enqueue(db, scope, channel):
        thread, run = str(uuid4()), str(uuid4())
        db.execute(
            "INSERT INTO langgraph.oss_threads(thread_id,metadata) VALUES (%s,%s)",
            (thread, Jsonb({"channel": channel})),
        )
        rt._enqueue_run(run, scope, {}, thread, Mock())
        queued.append(run)
        return run

    with rt._dedicated_db() as db:
        try:
            a, b = scopes
            backlog = [enqueue(db, a, "whatsapp") for _ in range(4)]
            assert rt._claim_run(db, scopes)["run_id"] == backlog[0]
            assert rt._claim_run(db, scopes)["run_id"] == backlog[1]
            other = enqueue(db, b, "whatsapp")
            web = enqueue(db, a, "web")
            assert rt._claim_run(db, scopes)["run_id"] == web
            assert rt._claim_run(db, scopes)["run_id"] == other
            assert rt._claim_run(db, scopes)["run_id"] == backlog[2]
        finally:
            db.execute(
                "DELETE FROM langgraph.oss_threads WHERE thread_id IN (SELECT thread_id FROM langgraph.oss_runs WHERE assistant_id=ANY(%s))",
                (scopes,),
            )
            db.execute(
                "DELETE FROM langgraph.oss_runs WHERE assistant_id=ANY(%s)", (scopes,)
            )
