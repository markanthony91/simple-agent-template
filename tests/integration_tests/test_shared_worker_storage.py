"""Real HTTP, separate Runtime processes and ephemeral disks sharing session pins."""

import asyncio
from collections import Counter
from http.server import ThreadingHTTPServer
import json
import os
import secrets
import subprocess
import sys
import threading
from contextlib import ExitStack
from uuid import uuid4

import httpx
import pytest

from scripts.apply_postgres_migrations import main as migrate
from scripts.benchmark_oss_capacity import (
    MARKERS,
    Model,
    free_port,
    provision,
    start,
    turn,
    wait_ready,
)
from simple_agent.services.okf_store import PersistentOKFStore
from simple_agent.services.session_store import SessionStore
from simple_agent.services.simulator_store import DEFAULT_FIXTURE, SimulatorStore
from simple_agent.services.tool_registry import ToolRegistry
from tests.integration_tests.test_independent_replica_storage import (
    ROOTS,
    bundle,
    probe,
)


def test_volume_owner_serves_two_execution_disks_after_a_new_release(
    tmp_path, monkeypatch
):
    dsn, redis = (
        os.getenv("OSS_REDIS_TEST_DATABASE_URL"),
        os.getenv("OSS_REDIS_TEST_URL"),
    )
    if not dsn or not redis:
        pytest.skip("requires disposable PostgreSQL and Redis")
    monkeypatch.setenv("OKF_RAW_PILOT_SCOPE_ID", "2")
    origin = tmp_path / "owner"
    for var, directory in ROOTS.items():
        monkeypatch.setenv(var, str(origin / directory))
    for var, value in dict(
        SESSION_BACKEND="postgres", SESSION_DATABASE_URL=dsn
    ).items():
        monkeypatch.setenv(var, value)
    migrate()
    store = PersistentOKFStore()
    registry = ToolRegistry()
    registry.set_enabled("calculator", False)
    simulator = SimulatorStore.for_portfolio(7)
    simulator.save(DEFAULT_FIXTURE)
    base_env = {
        **os.environ,
        "LANGGRAPH_STRICT_MSGPACK": "true",
        "OSS_RUNTIME_API_TOKEN": secrets.token_hex(24),
        "RUNTIME_REPLICA_STORAGE_TOKEN": secrets.token_hex(24),
        "OSS_RUNTIME_REDIS_URL": redis,
        "OSS_RUNTIME_WORKERS": "1",
        "OSS_RUNTIME_PARALLEL_ASSISTANTS": str(uuid4()),
    }
    prefix = str(uuid4())

    def publish(word):
        key = prefix + word
        snapshot = store.import_bundle(word, "0.2", bundle(word))["bundle_id"]
        SessionStore().ensure_portfolio(key, 7, "synthetic", snapshot)
        return key, word

    old = publish("safira")
    with ExitStack() as stack:

        def server(name, env):
            port = free_port()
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
                env,
                tmp_path / (name + ".log"),
            )
            url = "http://127.0.0.1:" + str(port)
            wait_ready(lambda: httpx.get(url + "/info", timeout=2).is_success, process)
            return url

        model = ThreadingHTTPServer(("127.0.0.1", 0), Model)
        model.delay, model.gates, model.calls = 0.02, {}, Counter()
        threading.Thread(target=model.serve_forever, daemon=True).start()
        stack.callback(model.server_close)
        stack.callback(model.shutdown)
        base_env.update(
            LLM_BASE_URL=f"http://127.0.0.1:{model.server_port}/v1",
            LLM_MODEL="synthetic",
            LLM_API_KEY="local-only",
        )
        owner = server("owner", {**base_env, "OSS_RUNTIME_REDIS_ENABLED": "true"})
        headers = {"X-Api-Key": base_env["OSS_RUNTIME_API_TOKEN"]}

        async def assistants():
            async with httpx.AsyncClient(headers=headers) as client:
                return [await provision(client, owner, index) for index in (0, 1)]

        ids = asyncio.run(assistants())
        clients = []
        for number in ("a", "b"):
            roots = {
                key: str(tmp_path / number / value) for key, value in ROOTS.items()
            }
            env = {
                **base_env,
                **roots,
                "OSS_RUNTIME_REDIS_ENABLED": "true",
                "OSS_RUNTIME_WORKER_ONLY": "true",
                "OSS_RUNTIME_PARALLEL_ASSISTANTS": ids[1],
                "RUNTIME_REPLICA_STORAGE_URL": owner,
            }
            url = server(number, env)
            assert httpx.get(url + "/info").json()["role"] == "worker"
            assert (
                httpx.post(
                    url + "/threads",
                    headers={"X-Api-Key": base_env["OSS_RUNTIME_API_TOKEN"]},
                ).status_code
                == 404
            )
            # Reuse the same interpreter across administrative changes to catch stale caches.
            client = subprocess.Popen(
                [
                    sys.executable,
                    "-u",
                    "-m",
                    "tests.integration_tests.test_shared_worker_storage",
                ],
                env=env,
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                text=True,
            )
            stack.callback(client.wait, 10)
            stack.callback(client.terminate)
            clients.append(client)

        def read(client, pairs):
            client.stdin.write(json.dumps(pairs) + "\n")
            client.stdin.flush()
            return json.loads(client.stdout.readline())

        async def concurrent_turns():
            # Only the owner can process the first thread. Hold all three model calls
            # until in-flight to prove both one-slot replicas actually executed turns.
            tasks = []
            async with httpx.AsyncClient(headers=headers, timeout=30) as client:
                try:
                    for i in (0, 1, 1):
                        thread = str(uuid4())
                        tag = thread.replace("-", "") + "-1"
                        model.gates[tag] = threading.Event()
                        out = await client.post(
                            owner + "/threads",
                            json={
                                "thread_id": thread,
                                "metadata": {"assistant_id": ids[i]},
                            },
                        )
                        out.raise_for_status()
                        tasks.append(
                            asyncio.create_task(
                                turn(client, owner, thread, ids[i], tag, MARKERS[i])
                            )
                        )
                        async with asyncio.timeout(20):
                            while model.calls[tag] != 1:
                                if tasks[-1].done():
                                    pytest.fail(
                                        "turn ended before the synthetic provider gate"
                                    )
                                await asyncio.sleep(0.03)
                finally:
                    for gate in model.gates.values():
                        gate.set()
                    results = await asyncio.gather(*tasks)
                assert len(results) == 3 and all("error" not in row for row in results)
                assert list(model.calls.values()) == [1, 1, 1]

        asyncio.run(concurrent_turns())
        before = [read(client, [old]) for client in clients]
        assert before[0] == before[1]
        assert (
            old[1] in before[0]["reads"][0][1]
            and "calculator" not in before[0]["enabled"]
        )
        registry.set_enabled("calculator", True)
        simulator.save({**DEFAULT_FIXTURE, "customer_id": "SYNTHETIC-V2"})
        new = publish("rubi")
        after = [read(client, [old, new]) for client in clients]
        assert after[0] == after[1]
        assert after[0]["reads"][0] == before[0]["reads"][0]
        assert new[1] in after[0]["reads"][1][1]
        assert after[0]["active"] == store.active_bundle_id() != before[0]["active"]
        assert (
            "calculator" in after[0]["enabled"]
            and after[0]["fixture"]["customer_id"] == "SYNTHETIC-V2"
        )
        assert (
            SessionStore().read(old[0])["fixture"]["customer_id"]
            == DEFAULT_FIXTURE["customer_id"]
        )
        assert SessionStore().read(new[0])["fixture"]["customer_id"] == "SYNTHETIC-V2"
        with pytest.raises(ValueError, match="portfolio_scope_mismatch"):
            SessionStore().ensure_portfolio(
                old[0], 8, "foreign", store.active_bundle_id()
            )
        for number in ("a", "b"):
            assert len(list((tmp_path / number / "okf" / "bundles").iterdir())) == 2
            assert not list((tmp_path / number / "sim").rglob("*.json"))
            assert not list((tmp_path / number / "tools").rglob("*.json"))

        check_scoped_policies(store, clients, read, prefix)


def check_scoped_policies(store, clients, read, prefix):
    from .test_fastcollect_modality_latency import (
        POLICY_PATH,
        USEDIGI_POLICY,
        USEDIGI_POLICY_PATH,
    )

    sessions = []
    limits = []
    for scope, policy_path in ((2, USEDIGI_POLICY_PATH), (5, POLICY_PATH)):
        SimulatorStore.for_portfolio(scope).save(
            {
                **DEFAULT_FIXTURE,
                "company": "laboratorio",
                "institution": "Carteira",
                "product": "Produto",
            }
        )
        for limit in (scope + 1, scope + 2):
            key = f"{prefix}-{scope}-{limit}"
            snapshot = store.portfolio_snapshot_id(scope, "synthetic", key)
            store.cache_portfolio_bundle(
                snapshot,
                {
                    "index.md": "# Teste",
                    policy_path: USEDIGI_POLICY.replace(
                        "max_installments: 3", f"max_installments: {limit}"
                    ),
                },
            )
            SessionStore().ensure_portfolio(key, scope, "synthetic", snapshot)
            sessions.append(key)
            limits.append(limit)
            # Revisit every prior session through both worker disks after each publication.
            for client in clients:
                assert read(client, {"options": sessions}) == limits


def test_execution_replica_claims_only_chat_graphs(monkeypatch):
    dsn = os.getenv("OSS_REDIS_TEST_DATABASE_URL")
    if not dsn:
        pytest.skip("requires disposable PostgreSQL")
    from simple_agent import oss_runtime as rt

    monkeypatch.setenv("SESSION_DATABASE_URL", dsn)
    monkeypatch.setenv("SESSION_BACKEND", "postgres")
    monkeypatch.setenv("LANGGRAPH_STRICT_MSGPACK", "true")
    monkeypatch.delenv("OSS_RUNTIME_WORKER_ONLY", raising=False)
    monkeypatch.setenv("OSS_RUNTIME_API_TOKEN", "t" * 32)
    rt._setup()
    monkeypatch.setenv("OSS_RUNTIME_WORKER_ONLY", "true")
    rt._setup()
    names = ["agent", "okf_admin", "raw_compiler"]
    ids = {name: str(uuid4()) for name in names}
    expected = set()
    inserted = []
    with rt._dedicated_db() as db:
        try:
            for name, identifier in ids.items():
                db.execute(
                    "INSERT INTO langgraph.legacy_assistants(assistant_id,graph_id,record,source_sha256,hostname) VALUES(%s,%s,'{}','test','local')",
                    (identifier, name),
                )
                for key in [name, identifier]:
                    run = str(uuid4())
                    inserted.append(run)
                    db.execute(
                        "INSERT INTO langgraph.oss_runs(run_id,assistant_id,input) VALUES(%s,%s,'{}')",
                        (run, key),
                    )
                    if name == "agent":
                        expected.add(run)
            rows = [rt._claim_run(db, [*names, *ids.values()]) for _ in range(3)]
            assert {row["run_id"] for row in rows[:2]} == expected
            assert rows[2] is None
        finally:
            db.execute(
                "DELETE FROM langgraph.oss_runs WHERE run_id::text=ANY(%s)",
                (inserted,),
            )
            db.execute(
                "DELETE FROM langgraph.legacy_assistants WHERE assistant_id::text=ANY(%s)",
                (list(ids.values()),),
            )


if __name__ == "__main__":
    for line in sys.stdin:
        request = json.loads(line)
        if isinstance(request, dict):
            from simple_agent.services.payment_options import payment_options

            answers = [
                payment_options(SessionStore().read(key), "installment")
                for key in request["options"]
            ]
            print(json.dumps([opt and opt["installments"] for opt in answers]))
        else:
            print(json.dumps(probe(request)))
