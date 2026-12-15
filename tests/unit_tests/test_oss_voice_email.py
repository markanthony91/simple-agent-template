from decimal import Decimal
from uuid import uuid4

import pytest
from starlette.testclient import TestClient

from simple_agent import oss_runtime
from simple_agent.tools import payment_tools


def test_voice_email_endpoint_requires_runtime_key_and_scope(monkeypatch):
    monkeypatch.setenv("OSS_RUNTIME_API_TOKEN", "x" * 64)
    sent = []
    monkeypatch.setattr(
        oss_runtime,
        "send_voice_demo_email",
        lambda *args, **kwargs: (
            sent.append((args, kwargs)) or {"sent": True, "status": "accepted"}
        ),
    )
    payload = {
        "scope_id": 2,
        "session_id": "11111111-1111-4111-8111-111111111111",
        "contact_name": "Pessoa Sintetica",
        "credor": "Usedigi",
        "produto": "Consignado",
        "valor_divida": "100.00",
        "email": "marcelo@example.test",
        "latest_user_message": "Envie para marcelo@example.test",
        "forma_pagamento": "PIX",
        "parcelas": 1,
        "valor_total": "100.00",
    }
    client = TestClient(oss_runtime.app)
    path = "/integrations/elevenlabs/send-demo-email"
    assert client.post(path, json=payload).status_code == 401
    headers = {"X-Api-Key": "x" * 64}
    assert (
        client.post(path, json={**payload, "scope_id": 1}, headers=headers).status_code
        == 400
    )
    assert (
        client.post(
            path, json={**payload, "unexpected": 1}, headers=headers
        ).status_code
        == 400
    )
    result = client.post(path, json=payload, headers=headers)
    assert result.status_code == 200
    assert result.json()["success"] is True
    assert sent[0][1] == {"scope_id": 2, "product": "Consignado", "status_only": False}
    assert (
        client.post(
            path, json={**payload, "status_only": "false"}, headers=headers
        ).status_code
        == 400
    )
    assert (
        client.post(
            path, json={**payload, "status_only": True}, headers=headers
        ).status_code
        == 200
    )
    assert sent[-1][1]["status_only"] is True

    def timeout(*args, **kwargs):
        raise TimeoutError

    monkeypatch.setattr(oss_runtime, "send_voice_demo_email", timeout)
    delayed = client.post(path, json=payload, headers=headers).json()
    assert delayed["success"] is False and delayed["status"] == "unknown"
    assert sent[0][0][8] == Decimal("100.00")


def test_usedigi_voice_email_selects_only_scope_two(monkeypatch):
    calls = []

    def request(path, payload=None, timeout=15, scope_id=1):
        calls.append((path, scope_id, payload))
        if path.endswith("/channels"):
            return {
                "scope_id": 2,
                "scope_revision": 4,
                "channels": [
                    {
                        "channel": "email",
                        "enabled": True,
                        "template_id": "usedigi-template",
                        "template_revision": 2,
                        "required": [
                            "nome",
                            "credor",
                            "produto",
                            "forma_pagamento",
                            "valor",
                            "payment_date",
                            "codigo_pagamento",
                        ],
                    }
                ],
            }
        return {**payload, "status": "accepted", "code": "accepted_not_delivery"}

    monkeypatch.setattr(payment_tools, "request_json", request)
    result = payment_tools.send_voice_demo_email(
        "11111111-1111-4111-8111-111111111111",
        "Pessoa Sintetica",
        "Usedigi",
        "100.00",
        "marcelo@example.test",
        "Envie para marcelo@example.test",
        "PIX",
        1,
        Decimal("100.00"),
        scope_id=2,
        product="Consignado",
    )
    assert result["sent"] is True
    assert [scope for _, scope, _ in calls] == [2, 2]
    assert calls[1][2]["template_id"] == "usedigi-template"
    assert calls[1][2]["values"]["produto"] == "Consignado"


def _send(session, status_only=False, scope_id=5):
    return payment_tools.send_voice_demo_email(
        session,
        "Pessoa Teste",
        "FastCollect",
        "1200.00",
        "teste@example.test",
        "teste@example.test",
        "BOLETO",
        3,
        Decimal("1200.00"),
        scope_id=scope_id,
        status_only=status_only,
    )


@pytest.fixture
def voice_console(monkeypatch):
    calls = []
    responses = []

    def request(path, payload=None, timeout=15, scope_id=1):
        calls.append((path, payload, timeout, scope_id))
        if path.endswith("/channels"):
            return {
                "scope_id": scope_id,
                "scope_revision": 1,
                "channels": [
                    {
                        "channel": "email",
                        "template_id": "template",
                        "template_revision": 2,
                        "enabled": True,
                        "required": ["valor", "credor", "payment_date"],
                    }
                ],
            }
        response = responses.pop(0)
        if isinstance(response, Exception):
            raise response
        return {
            "request_id": payload["request_id"],
            "decision_id": payload["decision_id"],
            "channel": "email",
            **response,
        }

    monkeypatch.setattr(payment_tools, "request_json", request)
    return calls, responses


@pytest.mark.parametrize("scope", [2, 5])
@pytest.mark.parametrize(
    "failure",
    [
        payment_tools.ChannelConsoleError(
            "channel_console_unavailable", outcome_unknown=True
        ),
        payment_tools.ChannelConsoleError("channel_console_invalid_response"),
        {"status": "unknown"},
        {"status": "accepted", "request_id": "different"},
    ],
)
def test_ambiguous_send_queries_same_payload_only_once(voice_console, scope, failure):
    calls, responses = voice_console
    responses.extend(
        [
            failure,
            {
                "status": "accepted",
                "provider_id": "receipt",
                "code": "accepted_not_delivery",
            },
        ]
    )
    result = _send(str(uuid4()), scope_id=scope)
    assert result["sent"] and result["provider_id"] == "receipt"
    assert [path for path, *_ in calls] == [
        "/api/engine/v1/channels",
        "/api/engine/v1/dispatch",
        "/api/engine/v1/dispatch/status",
    ]
    assert calls[1][1] == calls[2][1]
    assert all(row[3] == scope for row in calls)
    assert sum(row[2] for row in calls) <= 17


@pytest.mark.parametrize(
    "failure",
    [
        payment_tools.ChannelConsoleError("dispatch_not_started"),
        payment_tools.ChannelConsoleError("request_id_reused"),
        payment_tools.ChannelConsoleError(
            "channel_console_unavailable", outcome_unknown=True
        ),
        {"status": "unknown"},
        {"status": "accepted", "decision_id": "another"},
        {"status": "accepted", "channel": "sms"},
    ],
)
def test_lookup_never_sends_or_assumes_success(voice_console, failure):
    calls, responses = voice_console
    responses.append(failure)
    result = _send(str(uuid4()), status_only=True)
    assert not result["sent"] and result["status"] == "unknown"
    assert len(calls) == 2 and calls[-1][0] == "/api/engine/v1/dispatch/status"


def test_status_reuses_original_id_and_does_not_repeat_failed_send(voice_console):
    calls, responses = voice_console
    session = str(uuid4())
    responses.extend([{"status": "failed"}, {"status": "failed"}])
    assert _send(session)["status"] == "failed"
    assert _send(session, status_only=True)["status"] == "failed"
    assert calls[1][0] == "/api/engine/v1/dispatch"
    assert calls[3][0] == "/api/engine/v1/dispatch/status"
    assert calls[1][1] == calls[3][1]


def test_legacy_timeout_does_not_query_portfolio_status(voice_console):
    calls, responses = voice_console
    responses.append(
        payment_tools.ChannelConsoleError(
            "channel_console_unavailable", outcome_unknown=True
        )
    )
    assert _send(str(uuid4()), scope_id=1)["status"] == "unknown"
    assert [call[2] for call in calls] == [5, 15]


def test_only_initial_portfolio_catalog_failure_releases_session(monkeypatch):
    def unavailable(path, **kwargs):
        assert path.endswith("/channels")
        raise payment_tools.ChannelConsoleError("channel_console_unavailable")

    monkeypatch.setattr(payment_tools, "request_json", unavailable)
    initial = {"sent": False, "reason": "channel_console_unavailable"}
    assert _send(str(uuid4()), scope_id=1) == initial
    assert _send(str(uuid4())) == {**initial, "dispatch_started": False}
    assert _send(str(uuid4()), status_only=True) == {
        "sent": False,
        "status": "unknown",
        "code": "channel_console_unavailable",
    }


def test_status_lookup_recovers_after_lost_response(voice_console):
    calls, responses = voice_console
    responses.extend([{"status": "accepted"}, {"status": "accepted"}])
    session = str(uuid4())
    _send(session)
    assert _send(session, status_only=True)["sent"] is True
    assert calls[1][1] == calls[3][1]
    assert [r[0] for r in calls].count("/api/engine/v1/dispatch") == 1


def test_dispatch_rejection_does_not_release_session(voice_console):
    calls, responses = voice_console
    responses.append(payment_tools.ChannelConsoleError("request_id_reused"))
    result = _send(str(uuid4()))
    assert result == {
        "sent": False,
        "status": "failed",
        "code": "request_id_reused",
        "recipient": "<redacted>",
        "is_simulation": True,
    }
    assert len(calls) == 2
