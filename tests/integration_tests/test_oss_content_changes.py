"""Disposable PostgreSQL only. Verify actual HTTP, checkpoints, versions and receipts."""

import copy
import json
import os
from concurrent.futures import ThreadPoolExecutor
from uuid import uuid4

import psycopg
import pytest
from langchain_core.messages import AIMessage, HumanMessage, ToolMessage
from psycopg.types.json import Jsonb
from starlette.testclient import TestClient

from scripts.apply_postgres_migrations import main as migrate
from simple_agent import oss_runtime as rt
from simple_agent.services.payment_quote import workflow_payment_preview

# Valid wire shape, opaque to the Runtime. Real encryption is tested in the Central.
SEAL = "A" * 16 + "." + "B" * 22 + "==." + "C" * 44
WORKFLOW = """### Etapa 2
- **Saudação:** `Olá, {{customer_first_name}}! Como posso ajudar?`
### Etapa 13
```cash-quote
Hoje via {{payment_method}} o total é de {{total_amount}}.
Vamos continuar?
```
```installment-quote
O total é de {{total_amount}}.
{{installment_terms}}
Vamos continuar?
```
### Outra etapa
Vamos continuar?
"""


@pytest.fixture(scope="module")
def database():
    dsn = os.getenv("OSS_CONTENT_TEST_DATABASE_URL")
    if not dsn:
        pytest.skip("set OSS_CONTENT_TEST_DATABASE_URL to a disposable empty database")
    with psycopg.connect(dsn) as db:
        assert db.execute("SELECT to_regnamespace('langgraph')").fetchone()[0] is None
    with pytest.MonkeyPatch.context() as mp:
        for k, v in {
            "SESSION_DATABASE_URL": dsn,
            "SESSION_BACKEND": "postgres",
            "LANGGRAPH_STRICT_MSGPACK": "true",
            "OSS_RUNTIME_API_TOKEN": uuid4().hex,
            "CONTENT_CHANGES_ENABLED": "true",
        }.items():
            mp.setenv(k, v)
        migrate()
        rt._setup()
        yield {
            "X-Api-Key": os.environ["OSS_RUNTIME_API_TOKEN"],
            "X-Zerai-Version-Author": SEAL,
        }


def seed(kind, *, greeting=False):
    tenant, assistant, thread, source, message = [str(uuid4()) for _ in range(5)]
    session = uuid4().hex
    context = {
        "portfolio_context": {"scope_id": "2", "tenant_id": tenant},
        "active_workflow": WORKFLOW,
        "system_prompt": "Preserve",
        "agent_instructions": "Também",
    }
    record = {
        "assistant_id": assistant,
        "graph_id": "agent",
        "metadata": {"zerai_scope_id": "2", "zerai_tenant_id": tenant},
        "version": 1,
        "context": context,
    }
    metadata = {
        "demo_session_id": session,
        "assistant_id": assistant,
        "graph_id": "agent",
        "zerai_scope_id": "2",
    }
    method = "pix" if kind == "cash" else "boleto"
    offer = dict(
        payment_type=kind,
        source_message_id=source,
        offer_id=uuid4().hex,
        debt_amount="1250.00",
        negotiated_amount="1250.00",
        discount_amount="0",
        discount_percentage="0",
        installment_schedule=["416.67", "416.67", "416.66"],
    )
    text = workflow_payment_preview(offer, method, context, scope_id=2)
    messages = [
        HumanMessage(id=source, content="Simulação"),
        ToolMessage(
            id=str(uuid4()),
            tool_call_id=uuid4().hex,
            name="generate_payment_offer",
            content=json.dumps({"simulated": True, "offer": offer, "method": method}),
        ),
        AIMessage(
            id=message,
            content=text,
            additional_kwargs={
                "payment_quote_id": offer["offer_id"],
                "deterministic_reply": True,
            },
        ),
    ]
    if greeting:
        text = "Olá, Lia! Como posso ajudar?"
        messages = [
            HumanMessage(id=source, content="Oi"),
            AIMessage(id=message, content=[{"type": "text", "text": text}]),
        ]
    with rt._dedicated_db() as db, db.transaction():
        db.execute(
            "INSERT INTO langgraph.legacy_assistants (assistant_id,graph_id,record,source_sha256,hostname) VALUES (%s,'agent',%s,'synthetic','test')",
            (assistant, Jsonb(record)),
        )
        db.execute(
            "INSERT INTO langgraph.oss_threads (thread_id,metadata) VALUES (%s,%s)",
            (thread, Jsonb(metadata)),
        )
        db.execute(
            "INSERT INTO runtime.sessions(id,tenant_id,portfolio_id,state) VALUES (%s,%s,'2','{}')",
            (thread, tenant),
        )
        if greeting:
            db.execute(
                "UPDATE runtime.sessions SET state=%s WHERE id=%s",
                (Jsonb({"fixture": {"full_name": "Lia Teste"}}), thread),
            )
        rt._pinned_instruction_context(db, thread, context)
        graph = copy.copy(rt.agent_graph)
        graph.checkpointer = rt.OrderedPostgresSaver(db)
        graph.update_state(
            {"configurable": {"thread_id": thread}},
            {"messages": messages},
            as_node="model",
        )
    return (
        "/assistants/" + assistant,
        dict(
            version=1,
            category="Frase",
            scope_id=2,
            tenant_id=tenant,
            thread_id=thread,
            session_id=session,
            message_id=message,
            original=text,
            rewritten=text.replace(
                "Vamos continuar?", "Essa opção funciona para você?"
            ),
            request_key=uuid4().hex * 2,
            request_hash=uuid4().hex * 2,
        ),
        offer,
    )


@pytest.mark.parametrize("kind", ["cash", "installment"])
def test_same_request_concurrent_replay_and_pinning(database, kind):
    base, body, offer = seed(kind)
    url = base + "/content-changes"

    def post(_):
        return TestClient(rt.app, headers=database).post(url, json=body)

    with ThreadPoolExecutor(max_workers=6) as pool:
        results = list(pool.map(post, range(12)))
    assert all(r.status_code == 200 and r.json()["version"] == 2 for r in results)
    assert sum(not r.json()["replayed"] for r in results) == 1
    client = TestClient(rt.app, headers=database)
    assert (
        client.post(url, json={**body, "rewritten": "Outro?"}).json()["detail"]
        == "idempotency_conflict"
    )
    assert (
        client.post(url, json={**body, "request_key": uuid4().hex * 2}).json()["detail"]
        == "stale_revision"
    )
    rows = client.post(base + "/versions", json={}).json()
    assert [r["version"] for r in rows] == [2, 1]
    assert rows[0]["version_audit"] == {
        "seal": SEAL,
        "changed_fields": ["active_workflow"],
    }
    assert SEAL not in client.get(base).text
    active = rows[0]["context"]
    assert active["active_workflow"].count("Vamos continuar?") == 2
    assert {**active, "active_workflow": WORKFLOW} == rows[1]["context"]
    with rt._dedicated_db() as db:
        old = rt._pinned_instruction_context(db, body["thread_id"], active)
        new_id = str(uuid4())
        db.execute(
            "INSERT INTO langgraph.oss_threads (thread_id,metadata) VALUES (%s,'{}')",
            (new_id,),
        )
        new = rt._pinned_instruction_context(db, new_id, active)
        method = "pix" if kind == "cash" else "boleto"
        assert (
            workflow_payment_preview(offer, method, old, scope_id=2) == body["original"]
        )
        assert (
            workflow_payment_preview(offer, method, new, scope_id=2)
            == body["rewritten"]
        )
    assert (
        client.patch(
            base, json={"expected_version": 2, "context": rows[1]["context"]}
        ).json()["version"]
        == 3
    )
    assert post(None).json() == {**results[0].json(), "replayed": True}
    assert client.get(base).json()["context"] == rows[1]["context"]


@pytest.mark.parametrize("sources", [{"active_workflow": "global"}, None])
def test_rejections_and_unchanged(database, sources):
    base, b, _ = seed("installment")
    url = base + "/content-changes"
    c = TestClient(rt.app, headers=database)
    assert c.get(url).json()["status"] == "ready"
    assert (
        c.post(url, json=b, headers={"origin": "https://example.invalid"}).status_code
        == 403
    )
    for patch, code in [
        ({"tenant_id": str(uuid4())}, 403),
        ({"scope_id": 5}, 400),
        ({"session_id": uuid4().hex}, 422),
        ({"thread_id": str(uuid4())}, 422),
        ({"message_id": str(uuid4())}, 422),
        ({"rewritten": b["rewritten"].replace("1.250", "2.000")}, 422),
        ({"active_workflow": "rewrite"}, 400),
    ]:
        assert c.post(url, json={**b, **patch}).status_code == code
    assert (
        c.post(url, json=b, headers={"x-zerai-version-author": ""}).status_code == 400
    )
    b.pop("message_id")
    b["rewritten"] = b["original"]
    assert c.post(url, json=b).json()["status"] == "unchanged"
    assert c.post(url, json=b).json()["replayed"]
    assert c.get(base).json()["version"] == 1
    assert (
        c.patch(
            base,
            json={
                "context": {
                    **c.get(base).json()["context"],
                    "instruction_sources": sources,
                }
            },
        ).status_code
        == 200
    )
    assert (
        c.post(url, json={**b, "version": 2, "request_key": uuid4().hex * 2}).json()[
            "detail"
        ]
        == "global_workflow"
    )


def test_rollback_and_competing_keys(database, monkeypatch):
    base, b, _ = seed("cash")
    url = base + "/content-changes"
    c = TestClient(rt.app, headers=database)
    original = rt._save_assistant_version

    def fail(*args):
        original(*args)
        raise psycopg.OperationalError()

    with monkeypatch.context() as mp:
        mp.setattr(rt, "_save_assistant_version", fail)
        assert c.post(url, json=b).status_code == 503
    assert c.get(base).json()["version"] == 1
    with ThreadPoolExecutor(max_workers=5) as pool:
        results = list(
            pool.map(
                lambda _: c.post(url, json={**b, "request_key": uuid4().hex * 2}),
                range(10),
            )
        )
    assert sorted(r.status_code for r in results) == [200] + [409] * 9
    assert c.get(base).json()["version"] == 2


def test_private_route_and_scope_gate(database, monkeypatch):
    base, b, _ = seed("cash")
    url = base + "/content-changes"
    c = TestClient(rt.app, headers=database)
    assert TestClient(rt.app).get(url).status_code == 401
    assert c.get(url + "?scope_id=5").status_code == 403
    assert c.get("/assistants/agent/content-changes").status_code == 400
    assert c.get("/assistants/" + str(uuid4()) + "/content-changes").status_code == 403
    assert c.post(url, json={**b, "rewritten": "x" * 65537}).status_code == 413
    assert c.post(url, json={**b, "instruction": "x" * 4001}).status_code == 400
    assert c.post(url, json={**b, "version": True}).status_code == 400
    assert c.post(url, content="{}").status_code == 400
    old = c.get(base).json()
    assert (
        c.patch(
            base, json={"metadata": {**old["metadata"], "zerai_scope_id": "5"}}
        ).status_code
        == 200
    )
    assert c.get(url).status_code == 403
    assert c.post(url, json=b).status_code == 403
    monkeypatch.delenv("CONTENT_CHANGES_ENABLED")
    assert c.get(url).status_code == 404
    assert c.post(url, json=b).status_code == 404


def test_workflow_phrase_without_offer(database):
    base, body, _ = seed("cash", greeting=True)
    url = base + "/content-changes"
    client = TestClient(rt.app, headers=database)
    before = client.get(base).json()["context"]
    body["rewritten"] = "Olá, Lia! Em que posso ajudar hoje?"
    for patch, status in [
        ({"session_id": uuid4().hex}, 422),
        ({"scope_id": 5}, 400),
        ({"message_id": str(uuid4())}, 422),
        ({"rewritten": "Olá, Eva! Em que posso ajudar hoje?"}, 422),
        ({"rewritten": "Olá, Lia! Você aceita o desconto?"}, 422),
    ]:
        assert client.post(url, json={**body, **patch}).status_code == status
    assert client.get(base).json()["version"] == 1
    body.pop("message_id")
    assert client.post(url, json=body).json()["version"] == 2
    assert client.post(url, json=body).json()["replayed"]
    current = client.get(base).json()
    assert current["context"] == {
        **before,
        "active_workflow": WORKFLOW.replace(
            "Como posso ajudar?", "Em que posso ajudar hoje?"
        ),
    }
    assert "Lia" not in current["context"]["active_workflow"]
    assert (
        client.post(
            url, json={**body, "request_key": uuid4().hex * 2, "version": 2}
        ).json()["detail"]
        == "missing_origin"
    )
