"""Exercise free-text consent against a displayed simulated UseDigi quote."""

import json
from datetime import datetime, timedelta, timezone
from unittest.mock import Mock

import pytest
from langchain_core.messages import AIMessage

from simple_agent.services import negotiation_presentation, payment_quote
from simple_agent.services.session_store import SessionStore
from simple_agent.tools.payment_tools import generate_payment_offer
from tests.support.payment_consent import reply_to_quote
from tests.unit_tests.test_collection_identity_gates import call
from tests.unit_tests.test_offer_scenarios import prepared
from tests.unit_tests.test_pilot_journeys import PATH, assert_no_financial_action
from .test_mixed_portfolio_graph_journeys import say
from .test_payment_refusal_followup import conversation, quote_request


KEY = "usedigi-free-text"
PIX = {"policy_path": PATH, "payment_type": "cash", "method": "pix"}


def payment_runtime(isolated, scope=2):
    runtime = prepared(isolated, KEY)
    with SessionStore().transaction(KEY) as session:
        session.update(
            portfolio_scope_id=scope,
            portfolio_tenant_id="usedigi",
            name_context={"provided": True, "source": "form"},
        )
    return runtime


def payment_chat(runtime, scope=2, tenant="usedigi"):
    return conversation(
        runtime,
        quote_request("pix-preview"),
        say("Você quer seguir nas condições apresentadas?"),
        context={"portfolio_context": {"scope_id": scope, "tenant_id": tenant}},
    )


def show_preview(turn):
    messages = turn("Quero simular o pagamento à vista via Pix.")
    quote = json.loads(messages[-2].content)
    assert quote["simulated"] and not quote["created"]
    assert_no_financial_action(KEY)
    return quote


@pytest.mark.parametrize("answer", ["Pode seguir", "Topo"])
def test_workflow_installment_quote_allows_normal_consent(
    isolated, monkeypatch, answer
):
    classify = Mock(return_value="ACEITE")
    monkeypatch.setattr(negotiation_presentation, "_generate", classify)
    model, turn = conversation(
        payment_runtime(isolated),
        quote_request(
            "parcel-preview",
            payment_type="installment",
            method="boleto",
            installments=3,
        ),
        context={
            "portfolio_context": {"scope_id": 2, "tenant_id": "usedigi"},
            "active_workflow": (
                "```installment-quote\nSimulação: {{installment_terms}}. "
                "Total de {{total_amount}}. Quer seguir?\n```"
            ),
        },
    )
    messages = turn("Quero parcelar em três vezes no boleto.")
    quote = json.loads(messages[-2].content)
    assert quote["simulated"] and not quote["created"]
    assert messages[-1].content.startswith("Simulação: Boleto em ")
    assert messages[-1].content.endswith(
        f"Total de {payment_quote.brl(quote['offer']['negotiated_amount'])}. Quer seguir?"
    )
    assert "1ª parcela" not in messages[-1].content
    assert_no_financial_action(KEY)
    classify.assert_not_called()

    result = json.loads(turn(answer)[-2].content)
    assert result["created"] and result["payment"]["is_simulation"]
    assert result["offer"]["offer_id"] == quote["offer"]["offer_id"]
    assert model.calls == 1
    assert classify.call_count == (1 if answer == "Topo" else 0)


@pytest.mark.parametrize("answer", ["Topo", "Dá pra fechar"])
def test_accepts_explicit_free_text_without_another_chat_model_turn(
    isolated, monkeypatch, answer
):
    classify = Mock(return_value="ACEITE")
    monkeypatch.setattr(negotiation_presentation, "_generate", classify)
    model, turn = payment_chat(payment_runtime(isolated))
    quote = show_preview(turn)
    assert not payment_quote.natural_quote_acceptance(answer.casefold(), scope_id=2)
    classify.assert_not_called()

    result = json.loads(turn(answer)[-2].content)
    assert result["created"] and result["payment"]["is_simulation"]
    assert result["offer"]["offer_id"] == quote["offer"]["offer_id"]
    assert model.calls == 1
    classify.assert_called_once()
    assert classify.call_args.args[2] == {"resposta": answer.casefold()}
    session = SessionStore().read(KEY)
    assert [len(session[k]) for k in ("agreements", "payments", "deliveries")] == [
        1,
        1,
        0,
    ]


@pytest.mark.parametrize(
    "answer",
    [
        "Entendi.",
        "Isso é um acordo?",
        "Topo, mas prefiro boleto.",
        "Se der para parcelar, eu topo.",
        "Não vou fechar.",
    ],
)
def test_ineligible_reply_does_not_reach_classifier(isolated, monkeypatch, answer):
    classify = Mock(return_value="ACEITE")
    monkeypatch.setattr(negotiation_presentation, "_generate", classify)
    _, turn = payment_chat(payment_runtime(isolated))
    show_preview(turn)
    turn(answer)
    classify.assert_not_called()
    assert_no_financial_action(KEY)


@pytest.mark.parametrize("response", ["PENDENTE", "ACEITE, desde que", TimeoutError()])
def test_classifier_requires_an_explicit_result_and_fails_closed(
    isolated, monkeypatch, response
):
    classify = (
        Mock(side_effect=response)
        if isinstance(response, Exception)
        else Mock(return_value=response)
    )
    monkeypatch.setattr(negotiation_presentation, "_generate", classify)
    _, turn = payment_chat(payment_runtime(isolated))
    show_preview(turn)
    turn("Topo")
    classify.assert_called_once()
    assert_no_financial_action(KEY)


@pytest.mark.parametrize("condition", ["expired", "scope", "tenant", "without_preview"])
def test_classifier_requires_an_eligible_displayed_quote(
    isolated, monkeypatch, condition
):
    classify = Mock(return_value="ACEITE")
    monkeypatch.setattr(negotiation_presentation, "_generate", classify)
    scope = 7 if condition == "scope" else 2
    tenant = "other" if condition == "tenant" else "usedigi"
    runtime = payment_runtime(isolated, scope)
    _, turn = payment_chat(runtime, scope, tenant)
    if condition != "without_preview":
        show_preview(turn)
    if condition == "expired":
        with SessionStore().transaction(KEY) as session:
            session["pending_payment_quote"]["offer"]["expires_at"] = (
                datetime.now(timezone.utc) - timedelta(minutes=1)
            ).isoformat()

    turn("Topo")
    classify.assert_not_called()
    assert_no_financial_action(KEY)


@pytest.mark.parametrize("change", ["message_id", "message_text", "terms", "preview"])
def test_payment_tool_requires_the_exact_reply_and_displayed_terms(isolated, change):
    runtime = payment_runtime(isolated)
    quote = call(generate_payment_offer, runtime, **PIX)
    reply_to_quote(runtime, quote, "Topo")
    displayed, answer = runtime.state["messages"][-2:]
    with SessionStore().transaction(KEY) as session:
        pending = session["pending_payment_quote"]
        pending["acceptance_evidence"] = payment_quote.acceptance_evidence(
            pending, answer.id, payment_quote.reply_text(answer.content)
        )
    terms = dict(PIX)
    if change == "message_id":
        answer.id = "another-message"
    elif change == "message_text":
        answer.content = "Só quero ver as opções."
    elif change == "terms":
        terms["method"] = "boleto"
    elif change == "preview":
        runtime.state["messages"][-2] = AIMessage(
            content="Outro valor foi exibido.",
            additional_kwargs=displayed.additional_kwargs,
        )

    result = call(generate_payment_offer, runtime, **terms)
    assert not result["created"]
    assert_no_financial_action(KEY)
