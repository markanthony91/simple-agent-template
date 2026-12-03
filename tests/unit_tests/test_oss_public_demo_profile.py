import asyncio
import json
from contextlib import nullcontext
from types import SimpleNamespace

import httpx
import pytest
from pydantic import ValidationError

from simple_agent import oss_runtime
from simple_agent.services import channel_console
from simple_agent.services.identity_policy import FASTCOLLECT_DEMO_WORKFLOW


def test_demo_profile_validates_identity_fields():
    profile = {
        "full_name": "Pessoa Exemplo",
        "current_amount": "850.00",
        "days_overdue": 50,
        "cpf": "52998224725",
        "phone": "+5511999999999",
    }
    assert oss_runtime.DemoProfile.model_validate(profile).cpf == "52998224725"
    with pytest.raises(ValidationError):
        oss_runtime.DemoProfile.model_validate({**profile, "cpf": "11111111111"})
    with pytest.raises(ValidationError):
        oss_runtime.DemoProfile.model_validate(
            {**profile, "principal_balance": "500.00"}
        )


@pytest.mark.parametrize(
    "cpf,route_scope,assistant_scope,m2m_scope,binding_matches,expected,binding_checked",
    [
        ("12345678901", "5", "5", 5, True, 200, True),
        ("12345678901", "2", "2", 2, True, 400, False),
        ("12345678901", "5", "2", 2, True, 400, False),
        ("12345678901", "5", "5", 2, True, 400, True),
        ("12345678901", "5", "5", 5, False, 400, True),
        ("12345678901", "5", "5", 0, True, 400, True),
        ("12345678901", "5", "5", None, True, 400, False),
        ("12345678900", "5", "5", 5, True, 400, False),
        ("52998224725", "5", "5", None, True, 200, False),
        ("52998224725", "5", "5", 5, True, 200, False),
        ("52998224725", "2", "2", None, True, 200, False),
    ],
)
@pytest.mark.parametrize(
    "workflow_title,demo_setting,use_demo_workflow",
    [
        ("# Workflow operacional", None, False),
        (FASTCOLLECT_DEMO_WORKFLOW, None, True),
        (
            "# Workflow de demonstração v2 — FastCollect · Cartão de crédito PF · Escopo 5",
            "true",
            True,
        ),
        (FASTCOLLECT_DEMO_WORKFLOW, "false", False),
    ],
)
def test_thread_create_fastcollect_cpf_requires_matching_m2m_binding(
    monkeypatch,
    cpf,
    route_scope,
    assistant_scope,
    m2m_scope,
    binding_matches,
    expected,
    binding_checked,
    workflow_title,
    demo_setting,
    use_demo_workflow,
):
    assistant = "00000000-0000-4000-8000-000000000005"
    authorization = "Bearer " + "a" * 64
    runtime_token = "synthetic-runtime-key-" + "a" * 32
    requests = []
    pinned = []
    inserts = []
    client_type = httpx.AsyncClient

    def catalog(request):
        requests.append(request)
        assert request.method == "GET"
        assert request.url.path == "/api/demo/v1/portfolio"
        assert request.headers["authorization"] == authorization
        if m2m_scope == 0:
            return httpx.Response(401)
        return httpx.Response(
            200,
            json={
                "portfolio": {
                    "scope_id": m2m_scope,
                    "runtime_assistant_id": assistant
                    if binding_matches
                    else "another-assistant",
                }
            },
        )

    def insert(_sql, args):
        inserts.append(args)
        return SimpleNamespace(
            fetchone=lambda: {"thread_id": args[0], "metadata": args[1].obj}
        )

    if demo_setting is None:
        monkeypatch.delenv("FASTCOLLECT_WEB_DEMO_ENABLED", raising=False)
    else:
        monkeypatch.setenv("FASTCOLLECT_WEB_DEMO_ENABLED", demo_setting)
    monkeypatch.setenv("OSS_RUNTIME_API_TOKEN", runtime_token)
    monkeypatch.setenv("CHANNEL_CONSOLE_URL", "https://channels.example.test")
    monkeypatch.setattr(
        channel_console.httpx,
        "AsyncClient",
        lambda **kwargs: client_type(transport=httpx.MockTransport(catalog), **kwargs),
    )
    monkeypatch.setattr(
        oss_runtime,
        "_db",
        lambda: nullcontext(SimpleNamespace(execute=insert)),
    )
    monkeypatch.setattr(oss_runtime, "_thread", lambda *_args: None)
    monkeypatch.setattr(
        oss_runtime,
        "_assistant",
        lambda *_args: {
            "context": {
                "portfolio_context": {"scope_id": assistant_scope, "tenant_id": "demo"},
                "active_workflow": workflow_title + "\n\nDemonstração",
            }
        },
    )
    monkeypatch.setattr(
        oss_runtime,
        "PostgresSessionStore",
        lambda: SimpleNamespace(
            ensure_portfolio=lambda *args, **kwargs: pinned.append((args, kwargs))
        ),
    )
    monkeypatch.setattr(oss_runtime, "portfolio_okf_configured", lambda: False)

    async def create():
        async with client_type(
            transport=httpx.ASGITransport(app=oss_runtime.app),
            base_url="http://runtime",
        ) as client:
            headers = {"X-Api-Key": runtime_token}
            if m2m_scope is not None:
                headers["X-Zerai-Demo-Chat-Authorization"] = authorization
            return await client.post(
                "/threads",
                headers=headers,
                json={
                    "scope_id": 5,
                    "active_workflow": FASTCOLLECT_DEMO_WORKFLOW,
                    "metadata": {
                        "assistant_id": assistant,
                        "zerai_scope_id": route_scope,
                        "demo_session_id": "1" * 32,
                        "name_provided_before_chat": True,
                    },
                    "demo_profile": {
                        "full_name": "Pessoa Sintetica",
                        "cpf": cpf,
                        "current_amount": "456.00",
                        "days_overdue": 60,
                    },
                },
            )

    response = asyncio.run(create())
    assert response.status_code == expected
    assert len(requests) == int(
        binding_checked
        or (use_demo_workflow and assistant_scope == "5" and m2m_scope is not None)
    )
    if expected == 200:
        assert len(inserts) == len(pinned) == 1
        assert pinned[0][0][1:] == (int(assistant_scope), "demo")
        assert pinned[0][1]["demo_profile"]["cpf"] == cpf
        authenticated = m2m_scope == 5 and (cpf == "12345678901" or use_demo_workflow)
        assert pinned[0][1]["authenticated_fastcollect_demo"] == authenticated
        assert pinned[0][1]["demo_cpf_step"] == (use_demo_workflow and authenticated)
    else:
        assert not inserts and not pinned
        assert response.json()["detail"] in {
            "invalid_demo_scope",
            "invalid_demo_profile",
        }


def test_public_demo_profile_is_pinned_to_assistant_scope(monkeypatch):
    pinned = []

    class DB:
        def execute(self, _sql, args):
            return SimpleNamespace(
                fetchone=lambda: {
                    "thread_id": args[0],
                    "metadata": args[1].obj,
                    "status": "idle",
                }
            )

    class Store:
        def ensure_portfolio(self, *args, **kwargs):
            pinned.append((args, kwargs))

    class Request:
        async def json(self):
            return {
                "thread_id": "00000000-0000-4000-8000-000000000099",
                "metadata": {
                    "assistant_id": "00000000-0000-4000-8000-000000000002",
                    "zerai_scope_id": "2",
                    "demo_session_id": "1" * 32,
                    "name_provided_before_chat": True,
                },
                "demo_profile": {
                    "full_name": "Mariane",
                    "current_amount": "456.00",
                    "days_overdue": 60,
                },
            }

    monkeypatch.setattr(oss_runtime, "_db", lambda: nullcontext(DB()))
    monkeypatch.setattr(oss_runtime, "_thread", lambda _db, _id: None)
    monkeypatch.setattr(
        oss_runtime,
        "_assistant",
        lambda _db, _id: {
            "context": {"portfolio_context": {"scope_id": "2", "tenant_id": "usedigi"}}
        },
    )
    monkeypatch.setattr(oss_runtime, "PostgresSessionStore", Store)
    monkeypatch.setattr(oss_runtime, "portfolio_okf_configured", lambda: False)
    request = Request()

    response = asyncio.run(oss_runtime.thread_create(request))
    assert response.status_code == 200
    assert json.loads(response.body)["metadata"]["zerai_scope_id"] == "2"
    assert pinned[0][0] == ("00000000-0000-4000-8000-000000000099", 2, "usedigi")
    assert pinned[0][1]["demo_profile"] == {
        "full_name": "Mariane",
        "current_amount": "456.00",
        "days_overdue": 60,
    }
    assert pinned[0][1]["name_provided"] is True

    # A previous process may have stored the thread before pinning its session.
    # Retrying the same request must repair the session before a send proceeds.
    existing = json.loads(response.body)
    monkeypatch.setattr(oss_runtime, "_thread", lambda _db, _id: existing)
    original_json = request.json

    async def retry():
        return {**(await original_json()), "if_exists": "do_nothing"}

    request.json = retry
    assert asyncio.run(oss_runtime.thread_create(request)).status_code == 200
    assert len(pinned) == 2

    async def changed_metadata():
        body = await retry()
        body["metadata"]["demo_session_id"] = "2" * 32
        return body

    request.json = changed_metadata
    assert asyncio.run(oss_runtime.thread_create(request)).status_code == 409
    assert len(pinned) == 2

    async def wrong_scope():
        body = await Request().json()
        body["metadata"]["zerai_scope_id"] = "1"
        return body

    request.json = wrong_scope
    assert asyncio.run(oss_runtime.thread_create(request)).status_code == 400
    assert len(pinned) == 2

    async def invalid_name_origin():
        body = await Request().json()
        body["metadata"]["name_provided_before_chat"] = False
        return body

    request.json = invalid_name_origin
    assert asyncio.run(oss_runtime.thread_create(request)).status_code == 400
