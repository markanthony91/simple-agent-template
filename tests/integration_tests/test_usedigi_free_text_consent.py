"""Exercise free-text consent against displayed simulated portfolio quotes."""

import json
from datetime import datetime, timedelta, timezone
from unittest.mock import Mock

import pytest
from langchain_core.messages import AIMessage, HumanMessage

from simple_agent import tool_middleware
from simple_agent.services import negotiation_presentation, payment_quote
from simple_agent.services.session_store import SessionStore
from simple_agent.tools import payment_tools
from simple_agent.tools.payment_tools import generate_payment_offer
from tests.support.payment_consent import reply_to_quote
from tests.unit_tests.test_collection_identity_gates import call
from tests.unit_tests.test_modality_policy_contract import prepare
from tests.unit_tests.test_offer_scenarios import prepared
from tests.unit_tests.test_pilot_journeys import PATH, assert_no_financial_action
from .test_mixed_portfolio_graph_journeys import say
from .test_payment_refusal_followup import conversation, quote_request


KEY = "portfolio-free-text"
TENANT = "synthetic"
PIX = {"policy_path": PATH, "payment_type": "cash", "method": "pix"}


def payment_runtime(isolated, scope=2, *, extended_installments=False):
    runtime = (
        prepare(isolated, KEY, amount="1250.00")[0]
        if extended_installments
        else prepared(isolated, KEY)
    )
    with SessionStore().transaction(KEY) as session:
        session.update(
            portfolio_scope_id=scope,
            portfolio_tenant_id=TENANT,
            name_context={"provided": True, "source": "form"},
        )
    return runtime


def payment_chat(runtime, scope=2, tenant=TENANT, *, guard=False):
    return conversation(
        runtime,
        quote_request("pix-preview"),
        say("Você quer seguir nas condições apresentadas?"),
        guard=guard,
        context={"portfolio_context": {"scope_id": scope, "tenant_id": tenant}},
    )


def show_preview(turn):
    messages = turn("Quero simular o pagamento à vista via Pix.")
    quote = json.loads(messages[-2].content)
    assert quote["simulated"] and not quote["created"]
    assert_no_financial_action(KEY)
    return quote


@pytest.mark.parametrize("answer", ["Pode seguir", "Topo"])
@pytest.mark.parametrize("scope", [2, 5])
def test_workflow_installment_quote_allows_normal_consent(
    isolated, monkeypatch, answer, scope
):
    classify = Mock(return_value="ACEITE")
    monkeypatch.setattr(negotiation_presentation, "_generate", classify)
    model, turn = conversation(
        payment_runtime(isolated, scope),
        quote_request(
            "parcel-preview",
            payment_type="installment",
            method="boleto",
            installments=3,
        ),
        context={
            "portfolio_context": {"scope_id": scope, "tenant_id": TENANT},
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


@pytest.mark.parametrize("answer", ["sim", "podemos fechar", "Bora concluir por mim"])
def test_workflow_cash_quote_allows_normal_consent(isolated, monkeypatch, answer):
    classify = Mock(return_value="ACEITE")
    monkeypatch.setattr(negotiation_presentation, "_generate", classify)
    model, turn = conversation(
        payment_runtime(isolated),
        quote_request("cash-preview"),
        context={
            "portfolio_context": {"scope_id": 2, "tenant_id": TENANT},
            "active_workflow": (
                "```cash-quote\nSua proposta à vista é de {{total_amount}}."
                "\nPagamento via {{payment_method}}.\nPodemos fechar assim?\n```"
            ),
        },
    )

    messages = turn("Quero simular o pagamento à vista via Pix.")
    quote = json.loads(messages[-2].content)
    assert quote["simulated"] and not quote["created"]
    total = payment_quote.brl(quote["offer"]["negotiated_amount"])
    assert messages[-1].content == (
        f"Sua proposta à vista é de {total}.\nPagamento via PIX.\nPodemos fechar assim?"
    )
    assert_no_financial_action(KEY)

    final = turn(answer)
    result = json.loads(final[-2].content)
    assert (
        result["created"] and result["offer"]["offer_id"] == quote["offer"]["offer_id"]
    )
    assert "informe o e-mail" in final[-1].content
    assert model.calls == 1
    assert classify.call_count == (1 if answer == "Bora concluir por mim" else 0)


@pytest.mark.parametrize("answer", ["quero fechar", "sim"])
def test_usedigi_recovers_cash_preview_after_unlinked_recap(isolated, answer):
    model, turn = conversation(
        payment_runtime(isolated),
        quote_request("cash-preview"),
        say("Como você optou pelo pagamento à vista, o valor total é de R$ 5.873,42."),
        context={
            "portfolio_context": {"scope_id": 2, "tenant_id": TENANT},
            "active_workflow": (
                "```cash-quote\nPara pagar à vista via {{payment_method}}, "
                "o total fica em {{total_amount}}.\nPodemos fechar nessas condições?\n```"
            ),
        },
    )
    previous = show_preview(turn)
    recap = turn("Qual era o valor confirmado?")[-1]
    assert not recap.additional_kwargs.get("payment_quote_id")

    refreshed = turn(answer)
    preview = json.loads(refreshed[-2].content)
    assert preview["simulated"] and not preview["created"]
    assert preview["offer"]["offer_id"] != previous["offer"]["offer_id"]
    assert (
        preview["offer"]["negotiated_amount"] == previous["offer"]["negotiated_amount"]
    )
    assert_no_financial_action(KEY)

    final = turn("podemos fechar")
    result = json.loads(final[-2].content)
    assert (
        result["created"]
        and result["offer"]["offer_id"] == preview["offer"]["offer_id"]
    )
    assert "informe o e-mail" in final[-1].content
    assert model.calls == 2


@pytest.mark.parametrize("answer", ["Topo", "Dá pra fechar"])
@pytest.mark.parametrize("scope", [2, 5])
def test_accepts_explicit_free_text_without_another_chat_model_turn(
    isolated, monkeypatch, answer, scope
):
    classify = Mock(return_value="ACEITE")
    monkeypatch.setattr(negotiation_presentation, "_generate", classify)
    model, turn = payment_chat(payment_runtime(isolated, scope), scope)
    quote = show_preview(turn)
    assert not payment_quote.natural_quote_acceptance(answer.casefold(), scope_id=2)
    classify.assert_not_called()

    result = json.loads(turn(answer)[-2].content)
    assert result["created"] and result["payment"]["is_simulation"]
    assert result["offer"]["offer_id"] == quote["offer"]["offer_id"]
    assert model.calls == 1
    classify.assert_called_once()
    data = classify.call_args.args[2]
    assert data["resposta"] == answer.casefold()
    if scope == 2:
        assert data["proposta_exibida"]["meio"] == "pix"
        assert data["proposta_exibida"]["parcelas"] == 1
    else:
        assert data == {"resposta": answer.casefold()}
    session = SessionStore().read(KEY)
    assert [len(session[k]) for k in ("agreements", "payments", "deliveries")] == [
        1,
        1,
        0,
    ]


def test_usedigi_guard_keeps_valid_free_text_acceptance(isolated, monkeypatch):
    classify = Mock(return_value="ACEITE")
    monkeypatch.setattr(negotiation_presentation, "_generate", classify)
    _, turn = payment_chat(payment_runtime(isolated), guard=True)
    quote = show_preview(turn)

    messages = turn("Topo")
    result = json.loads(messages[-2].content)
    assert result["created"] and result["payment"]["is_simulation"]
    assert result["offer"]["offer_id"] == quote["offer"]["offer_id"]
    assert "informe o e-mail" in messages[-1].content
    classify.assert_called_once()


@pytest.mark.parametrize(
    "answer,method",
    [
        ("Essa opção funciona pra mim", "boleto"),
        ("Pode fechar no boleto", "boleto"),
        ("Certo, bora fechar no PIX", "pix"),
    ],
)
def test_usedigi_classifies_reply_with_displayed_terms(
    isolated, monkeypatch, answer, method
):
    classify = Mock(return_value="ACEITE")
    monkeypatch.setattr(negotiation_presentation, "_generate", classify)
    model, turn = conversation(
        payment_runtime(isolated, extended_installments=True),
        quote_request(
            "installment", payment_type="installment", method="boleto", installments=4
        ),
        *([quote_request("cash-revision")] if method == "pix" else []),
        guard=True,
        context={
            "portfolio_context": {"scope_id": 2, "tenant_id": TENANT},
            "active_workflow": (
                "```installment-quote\n{{installment_terms}}. Total de {{total_amount}}.\n"
                "Pode ficar com essa condição?\n```\n"
                "```cash-quote\n{{payment_method}} à vista, total de {{total_amount}}.\n"
                "Podemos fechar assim?\n```"
            ),
        },
    )
    shown = turn("Quero simular boleto em quatro vezes.")
    if method == "pix":
        shown = turn("Mude para PIX à vista.")
    assert_no_financial_action(KEY)
    expected = json.loads(shown[-2].content)
    assert (
        expected["simulated"]
        and not expected["created"]
        and expected["method"] == method
    )
    count = 1 if method == "pix" else 4
    assert expected["offer"]["installments"] == count
    classify.assert_not_called()

    final = turn(answer)
    result = json.loads(final[-2].content)
    assert result["created"] and result["payment"]["method"] == method
    assert result["offer"]["installments"] == count
    assert result["offer"]["offer_id"] == expected["offer"]["offer_id"]
    assert "informe o e-mail" in final[-1].content
    assert model.calls == (2 if method == "pix" else 1)
    classify.assert_called_once()
    assert classify.call_args.args[2] == {
        "resposta": answer.casefold(),
        "proposta_exibida": {
            "meio": method,
            "parcelas": count,
            "total": payment_quote.brl(expected["offer"]["negotiated_amount"]),
            "fala_anterior": shown[-1].content,
        },
    }


@pytest.mark.parametrize(
    "answer,terms,kind",
    [
        (
            "Fecho se for em 5x",
            {"payment_type": "installment", "method": "boleto", "installments": 5},
            "revision",
        ),
        ("Bora fechar no PIX", {}, "revision"),
        ("Mudei de ideia, quero pagar pelo outro meio", {}, "revision"),
        ("Isso é um acordo?", {}, "question"),
        ("Não quero fechar", {}, "withdrawal"),
    ],
)
def test_usedigi_changes_questions_and_refusals_do_not_close(
    isolated, monkeypatch, answer, terms, kind
):
    classify = Mock(return_value="ACEITE")
    monkeypatch.setattr(negotiation_presentation, "_generate", classify)
    model, turn = conversation(
        payment_runtime(isolated, extended_installments=True),
        quote_request(
            "installment", payment_type="installment", method="boleto", installments=4
        ),
        quote_request("revision", **terms) if kind == "revision" else say("Entendi."),
        context={"portfolio_context": {"scope_id": 2, "tenant_id": TENANT}},
    )
    before = turn("Quero simular boleto em quatro vezes.")
    quote = json.loads(before[-2].content)
    assert quote["offer"]["installments"] == 4
    final = turn(answer)
    open_quote = SessionStore().read(KEY).get("pending_payment_quote")
    if kind == "revision":
        revised = json.loads(final[-2].content)
        assert revised["simulated"] and not revised["created"]
        assert revised["method"] == terms.get("method", "pix")
        assert revised["offer"]["installments"] == terms.get("installments", 1)
        assert revised["offer"]["offer_id"] != quote["offer"]["offer_id"]
        assert open_quote["offer"]["offer_id"] == revised["offer"]["offer_id"]
    elif kind == "question":
        assert open_quote["offer"]["offer_id"] == quote["offer"]["offer_id"]
    else:
        assert open_quote is None
    assert model.calls == 2
    classify.assert_not_called()
    assert_no_financial_action(KEY)


@pytest.mark.parametrize(
    "answer,classification",
    [
        ("Entendi", None),
        ("PIX", None),
        ("Essa opção funciona pra mim", "PENDENTE"),
        ("Topo", TimeoutError()),
    ],
)
def test_usedigi_uncertain_reply_keeps_same_quote_until_confirmed(
    isolated, monkeypatch, answer, classification
):
    classify = (
        Mock(side_effect=classification)
        if isinstance(classification, Exception)
        else Mock(return_value=classification)
    )
    monkeypatch.setattr(negotiation_presentation, "_generate", classify)
    question = "Podemos fechar assim?"
    model, turn = conversation(
        payment_runtime(isolated),
        quote_request("pix-preview"),
        guard=True,
        context={
            "portfolio_context": {"scope_id": 2, "tenant_id": TENANT},
            "active_workflow": (
                "```cash-quote\n{{payment_method}} à vista, total de {{total_amount}}.\n"
                f"{question}\n```"
            ),
        },
    )
    quote = show_preview(turn)
    pending = SessionStore().read(KEY)["pending_payment_quote"]

    uncertain = turn(answer)
    assert uncertain[-1].content == question
    assert (
        uncertain[-1].additional_kwargs["payment_quote_id"]
        == quote["offer"]["offer_id"]
    )
    assert SessionStore().read(KEY)["pending_payment_quote"] == pending
    assert model.calls == 1
    assert_no_financial_action(KEY)

    final = turn("Sim")
    result = json.loads(final[-2].content)
    assert (
        result["created"] and result["offer"]["offer_id"] == quote["offer"]["offer_id"]
    )
    assert "informe o e-mail" in final[-1].content
    assert model.calls == 1
    assert classify.call_count == (0 if classification is None else 1)


@pytest.mark.parametrize(
    "answer", ["Sim, confirmo a proposta", "Bora concluir por mim"]
)
@pytest.mark.parametrize(
    "question,terms",
    [
        ("Podemos fechar?", {}),
        (
            "Dá pra fechar assim?",
            {"payment_type": "installment", "method": "boleto", "installments": 3},
        ),
    ],
)
def test_usedigi_clarifies_before_accepting_same_quote(
    isolated, monkeypatch, answer, question, terms
):
    classify = Mock(return_value="ACEITE")
    monkeypatch.setattr(negotiation_presentation, "_generate", classify)
    clarification = (
        "Posso seguir com a proposta apresentada assim que você confirmar."
        if terms
        else "Se a condição apresentada funciona para você, basta me dizer."
    )
    premature_email = (
        [say("Qual é o seu e-mail para enviar o acordo?")] * 2 if terms else []
    )
    model, turn = conversation(
        payment_runtime(isolated),
        quote_request("preview", **terms),
        *premature_email,
        say(clarification),
        guard=True,
        context={"portfolio_context": {"scope_id": 2, "tenant_id": TENANT}},
    )
    before = turn("Quero simular as condições.")
    offer_id = before[-1].additional_kwargs["payment_quote_id"]
    pending = SessionStore().read(KEY)["pending_payment_quote"]

    clarified = turn(question)
    assert [message.type for message in clarified[len(before) :]] == ["human", "ai"]
    assert clarified[-1].content == clarification
    assert SessionStore().read(KEY)["pending_payment_quote"] == pending
    assert_no_financial_action(KEY)
    classify.assert_not_called()

    closed = json.loads(turn(answer)[-2].content)
    assert closed["created"] and closed["offer"]["offer_id"] == offer_id
    assert model.calls == 2 + len(premature_email)
    session = SessionStore().read(KEY)
    assert len(session["agreements"]) == len(session["payments"]) == 1
    assert not session["deliveries"]


@pytest.mark.parametrize(
    "correction",
    [
        "Não solicitei proposta, quero consultar.",
        "Na verdade, eu não quero mais essa proposta. Quero consultar o contrato.",
    ],
)
def test_usedigi_clears_withdrawn_quote_and_ignores_later_unqualified_acceptance(
    isolated, correction
):
    _, turn = conversation(
        payment_runtime(isolated),
        quote_request("preview"),
        quote_request("withdrawal-attempt"),
        say("Vamos voltar à consulta do seu contrato."),
        quote_request("reopen-attempt"),
        say("Qual é a sua dúvida sobre o contrato?"),
        context={"portfolio_context": {"scope_id": 2, "tenant_id": TENANT}},
    )
    show_preview(turn)

    for text in (correction, "sim"):
        messages = turn(text)
        refusal = json.loads(messages[-2].content)
        assert refusal["reason"] == "quote_withdrawn_by_customer"
        assert "pending_payment_quote" not in SessionStore().read(KEY)
        assert_no_financial_action(KEY)


@pytest.mark.parametrize(
    "answer",
    [
        "Entendi.",
        "Isso é um acordo?",
        "Topo, mas prefiro boleto.",
        "Se der para parcelar, eu topo.",
        "Não vou fechar.",
        "Topo em 5 vezes.",
        "Podemos fechar?",
        "Podemos fechar, mas prefiro boleto.",
    ],
)
@pytest.mark.parametrize("scope", [2, 5])
def test_ineligible_reply_does_not_reach_classifier(
    isolated, monkeypatch, answer, scope
):
    classify = Mock(return_value="ACEITE")
    monkeypatch.setattr(negotiation_presentation, "_generate", classify)
    _, turn = payment_chat(payment_runtime(isolated, scope), scope)
    show_preview(turn)
    turn(answer)
    classify.assert_not_called()
    assert_no_financial_action(KEY)


@pytest.mark.parametrize("response", ["PENDENTE", "ACEITE, desde que", TimeoutError()])
@pytest.mark.parametrize("scope", [2, 5])
def test_classifier_requires_an_explicit_result_and_fails_closed(
    isolated, monkeypatch, response, scope
):
    classify = (
        Mock(side_effect=response)
        if isinstance(response, Exception)
        else Mock(return_value=response)
    )
    monkeypatch.setattr(negotiation_presentation, "_generate", classify)
    _, turn = payment_chat(payment_runtime(isolated, scope), scope)
    show_preview(turn)
    turn("Topo")
    classify.assert_called_once()
    assert_no_financial_action(KEY)


@pytest.mark.parametrize(
    "condition", ["expired", "scope", "tenant", "without_preview", "without_form"]
)
@pytest.mark.parametrize("scope", [2, 5])
def test_classifier_requires_an_eligible_displayed_quote(
    isolated, monkeypatch, condition, scope
):
    classify = Mock(return_value="ACEITE")
    monkeypatch.setattr(negotiation_presentation, "_generate", classify)
    tenant = "other" if condition == "tenant" else TENANT
    runtime = payment_runtime(isolated, scope)
    if condition == "without_form":
        with SessionStore().transaction(KEY) as session:
            session.pop("name_context")
    _, turn = payment_chat(runtime, 7 if condition == "scope" else scope, tenant)
    if condition != "without_preview":
        show_preview(turn)
    if condition == "expired":
        with SessionStore().transaction(KEY) as session:
            session["pending_payment_quote"]["offer"]["expires_at"] = (
                datetime.now(timezone.utc) - timedelta(minutes=1)
            ).isoformat()

    turn("Topo")
    if condition == "without_form" and scope == 2:
        classify.assert_called_once()
        assert len(SessionStore().read(KEY)["agreements"]) == 1
    else:
        classify.assert_not_called()
        assert_no_financial_action(KEY)


@pytest.mark.parametrize(
    "change", ["message_id", "message_text", "terms", "preview", "scope", "tenant"]
)
@pytest.mark.parametrize("scope", [2, 5])
def test_payment_tool_requires_the_exact_reply_and_displayed_terms(
    isolated, change, scope
):
    runtime = payment_runtime(isolated, scope)
    runtime.context["portfolio_context"] = {"scope_id": scope, "tenant_id": TENANT}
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
    elif change == "scope":
        runtime.context["portfolio_context"]["scope_id"] = 7
    elif change == "tenant":
        runtime.context["portfolio_context"]["tenant_id"] = "other"

    result = call(generate_payment_offer, runtime, **terms)
    assert not result["created"]
    assert_no_financial_action(KEY)


def test_fastcollect_free_text_can_replay_only_the_same_agreement(isolated):
    runtime = payment_runtime(isolated, 5)
    runtime.context["portfolio_context"] = {"scope_id": 5, "tenant_id": TENANT}
    quote = call(generate_payment_offer, runtime, **PIX)
    reply_to_quote(runtime, quote, "Topo")
    answer = runtime.state["messages"][-1]
    with SessionStore().transaction(KEY) as session:
        pending = session["pending_payment_quote"]
        pending["acceptance_evidence"] = payment_quote.acceptance_evidence(
            pending, answer.id, payment_quote.reply_text(answer.content)
        )

    first = call(generate_payment_offer, runtime, **PIX)
    replay = call(generate_payment_offer, runtime, **PIX)
    assert first["created"] and replay["created"]
    assert first["agreement"]["agreement_id"] == replay["agreement"]["agreement_id"]
    assert first["payment"]["payment_id"] == replay["payment"]["payment_id"]
    session = SessionStore().read(KEY)
    assert len(session["agreements"]) == len(session["payments"]) == 1
    assert not session["deliveries"]


def test_usedigi_repeated_acceptance_keeps_registered_agreement(isolated, monkeypatch):
    classify = Mock(return_value="ACEITE")
    monkeypatch.setattr(negotiation_presentation, "_generate", classify)
    terms = {"payment_type": "installment", "method": "boleto", "installments": 4}
    _, turn = conversation(
        payment_runtime(isolated, extended_installments=True),
        quote_request("original", **terms),
        quote_request("reopen", **terms),
        quote_request("change-to-pix"),
        guard=True,
        context={"portfolio_context": {"scope_id": 2, "tenant_id": TENANT}},
    )
    turn("Posso dividir em quatro pagamentos no boleto?")
    first = json.loads(turn("Essa opção funciona pra mim")[-2].content)
    before = SessionStore().read(KEY)
    assert first["created"]

    for answer in ("Essa opção funciona pra mim", "Quero mudar para PIX"):
        messages = turn(answer)
        replay = json.loads(messages[-2].content)
        assert not replay["created"] and "simulated" not in replay
        assert replay["reason"] == "agreement_already_registered"
        assert replay["offer"] == before["offers"][first["offer"]["offer_id"]]
        assert replay["agreement"] == first["agreement"]
        assert replay["payment"] == first["payment"]
        assert not messages[-1].additional_kwargs.get("payment_quote_id")
        assert messages[-1].additional_kwargs["payment_agreement_created"]
        assert "já foi registrado" in messages[-1].content

    assert SessionStore().read(KEY) == before
    classify.assert_called_once()


@pytest.mark.parametrize("status", ["created", "payment_pending", "settled"])
def test_usedigi_existing_agreement_blocks_a_new_quote_without_legacy_preview(
    isolated, status
):
    runtime = payment_runtime(isolated)
    runtime.context["portfolio_context"] = {"scope_id": 2, "tenant_id": TENANT}
    with SessionStore().transaction(KEY) as session:
        session["agreements"]["old-offer"] = {
            "agreement_id": "old-agreement",
            "offer_id": "old-offer",
            "status": status,
        }
    result = call(
        generate_payment_offer, runtime, **{**PIX, "payment_type": "installment"}
    )
    assert result["reason"] == "agreement_already_registered"
    assert result["agreement"]["agreement_id"] == "old-agreement"
    assert result["offer"] is result["payment"] is None
    assert "pending_payment_quote" not in SessionStore().read(KEY)


def test_usedigi_retries_authorized_email_after_agreement_was_persisted(
    isolated, monkeypatch
):
    runtime = payment_runtime(isolated)
    runtime.context["portfolio_context"] = {"scope_id": 2, "tenant_id": TENANT}
    quote = call(generate_payment_offer, runtime, **PIX)
    reply_to_quote(runtime, quote, "Sim")
    address = "teste@example.test"
    messages = runtime.state["messages"]
    messages[-1:-1] = [
        HumanMessage(content=address),
        AIMessage(
            content=payment_quote.QUOTE_EMAIL_CONFIRMATION,
            additional_kwargs={"payment_quote_id": quote["offer"]["offer_id"]},
        ),
    ]
    first = call(generate_payment_offer, runtime, **PIX)
    assert first["created"]
    replay = call(generate_payment_offer, runtime, **PIX)
    assert replay["reason"] == "agreement_already_registered"
    dispatch = Mock(return_value={"sent": True})
    monkeypatch.setattr(tool_middleware, "send_payment_instruction_for_session", dispatch)
    state = SessionStore().read(KEY)
    assert not state["deliveries"]
    assert tool_middleware._send_accepted_quote_email(
        runtime, KEY, state, replay, messages, messages[-1]
    ) == {"sent": True}
    dispatch.assert_called_once_with(KEY, first["payment"]["payment_id"], address, address)

    messages.append(HumanMessage(content="Sim", id="new-acceptance"))
    assert tool_middleware._send_accepted_quote_email(
        runtime, KEY, state, replay, messages, messages[-1]
    ) is None
    dispatch.assert_called_once()


@pytest.mark.parametrize(
    "answer,addresses,provider_status,acknowledgements",
    [
        ("sim", ["primeiro@example.test"], "accepted", []),
        ("sim", ["primeiro@example.test"], "accepted", ["Entendi", "Certo"]),
        (
            "Pode seguir com a proposta.",
            ["primeiro@example.test"],
            "accepted",
            ["Podemos fechar?"],
        ),
        (
            "Pode concluir e mandar o resumo por lá.",
            ["primeiro@example.test", "correto@example.test"],
            "accepted",
            ["Posso fechar?", "Entendi", "Dá para concluir assim?"],
        ),
        ("Pode seguir", ["primeiro@example.test", "correto@example.test"], "accepted", []),
        ("sim", ["primeiro@example.test"], "failed", []),
        ("não", ["primeiro@example.test"], None, []),
        ("Sim, mas não envie", ["primeiro@example.test"], None, []),
        ("Aceito somente a proposta.", ["primeiro@example.test"], None, ["Podemos fechar?"]),
    ],
)
def test_usedigi_early_email_keeps_quote_and_requires_explicit_consent(
    isolated, monkeypatch, answer, addresses, provider_status, acknowledgements
):
    requests = []

    def channel_request(path, payload=None, *, scope_id, **kwargs):
        assert scope_id == 2
        if path.endswith("/channels"):
            return {
                "scope_id": 2,
                "scope_revision": 1,
                "channels": [
                    {
                        "channel": "email",
                        "enabled": True,
                        "template_id": "synthetic-template",
                        "template_revision": 1,
                        "required": [
                            "nome",
                            "forma_pagamento",
                            "valor",
                            "codigo_pagamento",
                        ],
                    }
                ],
            }
        assert path.endswith("/dispatch")
        assert payload["to"] == addresses[-1]
        assert payload["values"]["codigo_pagamento"].startswith("DUMMY-BOLETO-")
        requests.append(payload)
        return {"status": provider_status, "provider_id": "synthetic-provider"}

    monkeypatch.setattr(payment_tools, "request_json", channel_request)
    classify = Mock(
        return_value="PENDENTE" if answer == "Aceito somente a proposta." else "ACEITE"
    )
    monkeypatch.setattr(negotiation_presentation, "_generate", classify)
    model, turn = conversation(
        payment_runtime(isolated),
        quote_request(
            "usedigi-email-preview",
            payment_type="installment",
            method="boleto",
            installments=3,
        ),
        say("Entendido."),
        context={
            "portfolio_context": {"scope_id": 2, "tenant_id": TENANT},
            "active_workflow": (
                "```installment-quote\n{{installment_terms}}. Podemos fechar?\n```"
            ),
        },
    )
    preview = turn("Quero parcelar em três vezes no boleto.")
    quote_id = preview[-1].additional_kwargs["payment_quote_id"]
    for address in addresses:
        received = turn(address)[-1]
        assert received.additional_kwargs["payment_quote_id"] == quote_id
        assert received.content == payment_quote.QUOTE_EMAIL_CONFIRMATION
        assert address not in received.content
        assert_no_financial_action(KEY)
        assert not requests

    for acknowledgement in acknowledgements:
        reminder = turn(acknowledgement)[-1]
        assert reminder.content == payment_quote.QUOTE_EMAIL_CONFIRMATION
        assert reminder.additional_kwargs["payment_quote_id"] == quote_id
        assert_no_financial_action(KEY)
        assert not requests

    final = turn(answer)
    if provider_status is None:
        assert_no_financial_action(KEY)
        assert not requests
        return
    assert model.calls == 1
    outcome = json.loads(final[-2].content)
    assert outcome["created"] and outcome["offer"]["offer_id"] == quote_id
    assert "informe o e-mail" not in final[-1].content
    assert all(address not in final[-1].content for address in addresses)
    if provider_status == "accepted":
        assert "enviada com sucesso" in final[-1].content
    else:
        assert "Não foi possível solicitar o envio" in final[-1].content
    assert len(requests) == 1
    if answer == "Pode concluir e mandar o resumo por lá.":
        assert classify.call_args.args[2]["proposta_exibida"]["confirma_envio"] is True
    session = SessionStore().read(KEY)
    assert len(session["agreements"]) == len(session["deliveries"]) == 1
    assert next(iter(session["deliveries"].values()))["status"] == provider_status
    assert all(
        address.encode() not in SessionStore().database.read_bytes()
        for address in addresses
    )


@pytest.mark.parametrize("cash", [True, False])
def test_agreement_workflow_only_after_real_tool_commit(isolated, cash):
    from tests.unit_tests.test_direct_replies import (
        AGREEMENT,
        EMAIL_BLOCK,
        EMAIL_REQUEST,
        label_block,
    )

    terms = (
        {}
        if cash
        else dict(payment_type="installment", method="boleto", installments=3)
    )
    quote = (
        "```cash-quote\n{{payment_method}} por {{total_amount}}. Podemos fechar?\n```"
        if cash
        else "```installment-quote\n{{installment_terms}} por {{total_amount}}. Podemos fechar?\n```"
    )
    model, turn = conversation(
        payment_runtime(isolated),
        quote_request("proposal", **terms),
        context={
            "portfolio_context": {"scope_id": 2, "tenant_id": TENANT},
            "active_workflow": quote
            + "\n"
            + AGREEMENT
            + EMAIL_BLOCK
            + label_block(
                '{"boleto_code":"Código do boleto:","pix_code":"Código PIX:"}'
            ),
        },
    )
    preview = turn(
        "Quero pagar à vista por Pix"
        if cash
        else "Quero parcelar em três vezes no boleto"
    )
    assert "Apenas demonstração" not in preview[-1].content
    assert "Código do boleto:" not in preview[-1].content
    assert "Código PIX:" not in preview[-1].content
    assert "agreement_summary_fields" not in preview[-1].additional_kwargs
    assert_no_financial_action(KEY)

    final = turn("podemos fechar")
    result = json.loads(final[-2].content)
    assert result["created"]
    assert (
        result["offer"]["offer_id"] == preview[-1].additional_kwargs["payment_quote_id"]
    )
    fields = final[-1].additional_kwargs["agreement_summary_fields"]
    assert fields["payment_code"] == result["payment"]["payment_code"]
    expected = "Código PIX:" if cash else "Código do boleto:"
    assert f"{expected} {fields['payment_code']}" in final[-1].content.splitlines()
    assert fields["total_amount"] == payment_quote.brl(
        result["offer"]["negotiated_amount"]
    )
    assert final[-1].content.endswith(f"Apenas demonstração\n\n{EMAIL_REQUEST}")
    assert len(SessionStore().read(KEY)["agreements"]) == 1
    assert model.calls == 1
