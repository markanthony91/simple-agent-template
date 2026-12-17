from uuid import uuid4
from unittest.mock import Mock

import httpx
import pytest
from starlette.testclient import TestClient

from test_oss_assistant_provisioning import FakeDB
from simple_agent import oss_runtime as oss
from simple_agent.llm_control_plane import resolve_routes


@pytest.fixture
def pilot(monkeypatch):
    tenant, assistant = str(uuid4()), str(uuid4())
    monkeypatch.setenv("OSS_RUNTIME_API_TOKEN", "x" * 64)
    monkeypatch.setenv("SCOPE_ONE_OSS_TENANT_ID", tenant)
    monkeypatch.setenv("SCOPE_ONE_OSS_ASSISTANT_ID", assistant)
    monkeypatch.setenv("CHANNELS_LLM_CONTROL_ENABLED", "true")
    db = FakeDB()
    db.fetchone = lambda: next(
        (row for row in db.rows if row["record"]["assistant_id"] == db.params[0]), None
    )
    monkeypatch.setattr(oss, "_db", lambda: db)
    client = TestClient(oss.app, headers={"X-Api-Key": "x" * 64})
    payload = {
        "graph_id": "agent",
        "name": "Synthetic",
        "metadata": {"zerai_scope_id": "1", "zerai_tenant_id": tenant},
        "context": {
            "portfolio_context": {"scope_id": "1", "tenant_id": tenant},
            "agent_profile": {"name": "Synthetic"},
            "allowed_tools": ["utc_now"],
            "active_workflow": "workflow A",
            "system_prompt": "prompt A",
            "agent_instructions": "instructions A",
        },
    }
    return client, db, tenant, assistant, payload


def test_scope_one_requires_opt_in_and_exact_ids(pilot, monkeypatch):
    client, db, tenant, assistant, payload = pilot
    for _ in range(2):
        result = client.post("/assistants", json=payload)
        assert result.status_code == 200
        assert result.json()["assistant_id"] == assistant
        assert result.json()["context"] == payload["context"]
    assert len(db.records) == len(db.versions) == 1
    monkeypatch.setenv("SCOPE_ONE_OSS_ASSISTANT_ID", str(uuid4()))
    assert client.post("/assistants", json=payload).status_code == 409
    monkeypatch.setenv("SCOPE_ONE_OSS_TENANT_ID", str(uuid4()))
    assert client.post("/assistants", json=payload).status_code == 400
    monkeypatch.delenv("SCOPE_ONE_OSS_TENANT_ID")
    assert client.post("/assistants", json=payload).status_code == 400
    with pytest.raises(ValueError, match="invalid_portfolio_scope"):
        resolve_routes(payload["context"], assistant)


def test_pilot_resolver_never_falls_back(pilot, monkeypatch):
    _, _, tenant, assistant, payload = pilot
    monkeypatch.setenv("CHANNELS_LLM_RESOLVER_URL", "https://channels.invalid")
    monkeypatch.setenv("CHANNELS_LLM_RESOLVER_TOKEN", "f" * 64)
    value = {
        "tenant_id": tenant,
        "assistant_id": assistant,
        "scope_id": 1,
        "primary": {
            "model": "test",
            "integration_id": str(uuid4()),
            "base_url": "https://model.invalid",
            "api_key": "fake",
        },
    }
    get = Mock(
        return_value=httpx.Response(
            200, request=httpx.Request("GET", "https://channels.invalid"), json=value
        )
    )
    monkeypatch.setattr(httpx, "get", get)
    with pytest.raises(ValueError):
        resolve_routes(payload["context"], str(uuid4()))
    get.assert_not_called()
    assert (
        resolve_routes(payload["context"], assistant)["primary"]["model"].model_name
        == "test"
    )
    assert get.call_args.kwargs["params"]["scope_id"] == 1
    monkeypatch.delenv("SCOPE_ONE_OSS_ASSISTANT_ID")
    with pytest.raises(ValueError):
        resolve_routes(payload["context"], assistant)
    assert get.call_count == 1


def test_whatsapp_only_preserves_owner_and_snapshot(pilot, monkeypatch, isolated):
    from contextlib import nullcontext
    from types import SimpleNamespace
    from test_postgres_portfolio_session import FakeDB as Sessions
    from simple_agent.services import postgres_session_store as pg

    client, _, tenant, aid, payload = pilot
    ass = client.post("/assistants", json=payload).json()
    db = Sessions()
    monkeypatch.setenv("SESSION_DATABASE_URL", "postgresql://synthetic")
    monkeypatch.setattr(
        pg, "_pool", lambda _: SimpleNamespace(connection=lambda: nullcontext(db))
    )
    monkeypatch.setattr(oss, "portfolio_okf_configured", lambda: True)
    snapshot = Mock(return_value="portfolio-1-test")
    monkeypatch.setattr(oss, "active_snapshot", snapshot)
    prior = {"channel": "whatsapp", "scope_id": "1", "tenant_id": tenant}
    key = str(uuid4())
    for bad in ({"channel": "web"}, {"scope_id": 2}, {"tenant_id": str(uuid4())}):
        with pytest.raises(ValueError, match="pilot_scope_mismatch"):
            oss._prepare_pilot(ass, key, {**prior, **bad})
    with pytest.raises(ValueError, match="portfolio_scope_mismatch"):
        oss._prepare_pilot(ass, key, prior)
    sessions = pg.PostgresSessionStore()
    sessions.ensure_unbound(key, 1, str(uuid4()))
    with pytest.raises(ValueError, match="portfolio_scope_mismatch"):
        oss._prepare_pilot(ass, key, prior)
    db.row = None
    sessions.ensure_unbound(key, 1, tenant)
    snapshot.reset_mock()
    oss._prepare_pilot(ass, key, prior)
    state = db.row["state"]
    assert state["snapshot_id"] == "portfolio-1-test" and not state["identity_verified"]
    state["offers"]["check"] = "preserved"
    oss._prepare_pilot(ass, key, {**prior, "assistant_id": aid})
    assert db.row["state"]["offers"] == {"check": "preserved"}
    snapshot.assert_called_once_with(1, tenant)
    assert sessions.ensure_unbound(key, 1, tenant) is False
    monkeypatch.delenv("SCOPE_ONE_OSS_TENANT_ID")
    with pytest.raises(ValueError, match="pilot_scope_mismatch"):
        oss._prepare_pilot(ass, key, prior)


def test_preflight_is_private_and_refuses_missing_dependencies(pilot, monkeypatch):
    client, _, tenant, aid, payload = pilot
    assert client.post("/assistants", json=payload).status_code == 200
    url = f"/assistants/{aid}/whatsapp-pilot"
    assert TestClient(oss.app).get(url).status_code == 401
    assert client.get(url).status_code == 409
    monkeypatch.setattr(oss, "_redis_enabled", lambda: True)
    monkeypatch.setattr(oss, "portfolio_okf_configured", lambda: True)
    monkeypatch.setattr(oss, "active_snapshot", lambda s, t: None)
    assert client.get(url).status_code == 409
    monkeypatch.setattr(oss, "active_snapshot", lambda s, t: "portfolio-1-test")
    resolver = Mock(side_effect=httpx.ConnectError("local"))
    monkeypatch.setattr(oss, "resolve_routes", resolver)
    assert client.get(url).status_code == 409
    resolver.side_effect = None
    assert client.get(url).json() == {
        "tenant_id": tenant,
        "assistant_id": aid,
        "scope_id": 1,
    }
    assert client.patch(f"/assistants/{aid}", json={"metadata": {}}).status_code == 409
    assert client.get(f"/assistants/{uuid4()}/whatsapp-pilot").status_code == 409
    monkeypatch.setenv("CHANNELS_LLM_CONTROL_ENABLED", "false")
    assert client.get(url).status_code == 409


def test_no_implicit_creation_from_empty_workflow_or_bad_id(pilot, monkeypatch):
    client, db, _, _, payload = pilot
    monkeypatch.setenv("SCOPE_ONE_OSS_ASSISTANT_ID", "invalid")
    assert client.post("/assistants", json=payload).status_code == 400
    monkeypatch.setenv("SCOPE_ONE_OSS_ASSISTANT_ID", str(uuid4()))
    payload["context"]["active_workflow"] = " "
    assert client.post("/assistants", json=payload).status_code == 400
    assert not db.records


def test_other_assistant_cannot_claim_pilot_thread(pilot, monkeypatch):
    _, _, tenant, _, _ = pilot
    prior = {"channel": "whatsapp", "scope_id": "1", "tenant_id": tenant}
    with pytest.raises(ValueError, match="pilot_scope_mismatch"):
        oss._prepare_pilot({}, "thread", prior)
    for scope in (2, 5):
        oss._prepare_pilot({}, "thread", {**prior, "scope_id": scope})
    monkeypatch.delenv("SCOPE_ONE_OSS_ASSISTANT_ID")
    oss._prepare_pilot({}, "thread", prior)
