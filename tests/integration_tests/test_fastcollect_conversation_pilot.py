"""Exercise the FastCollect presentation pilot with a local policy and no provider."""

from unittest.mock import Mock

import pytest
from langchain.agents import create_agent
from langchain.agents.middleware import AgentMiddleware, hook_config
from langchain_core.messages import AIMessage, HumanMessage

from simple_agent.services import negotiation_presentation, payment_quote
from simple_agent.services.session_store import SessionStore
from tests.unit_tests.test_direct_replies import CountingModel
from tests.unit_tests.test_pilot_journeys import assert_no_financial_action

from . import test_fastcollect_modality_latency as baseline
from .test_mixed_portfolio_graph_journeys import say

setup = baseline.setup


def test_rogerio_presentation_keeps_discount_and_exact_acceptance(setup, monkeypatch):
    choose_style = Mock(side_effect=["acolher", "pratico", "orientar", "acolher"])
    monkeypatch.setattr(negotiation_presentation, "choose_style", choose_style)
    model = CountingModel(responses=[say("unexpected model call")])
    key = "conversation-pilot-rogerio"
    turn = setup(
        days=60,
        policy=baseline.PRINCIPAL_DEMO_POLICY,
        principal_demo=True,
        conversation_pilot=True,
    )(key, model, optimize=True)

    assert "Pix ou boleto" in turn("Quero a vista").content
    original = turn("Boleto")
    assert "R$ 1.200,00" in original.content and "DUMMY-" not in original.content

    inquiry = turn("Quero desconto")
    assert inquiry.additional_kwargs["negotiation_style"] == "orientar"
    assert "até 40%" in inquiry.content and "boleto" in inquiry.content
    assert "?" not in inquiry.content
    assert_no_financial_action(key)

    quoted = turn("20%")
    assert quoted.additional_kwargs["negotiation_style"] == "acolher"
    assert "orientar" not in choose_style.call_args.kwargs["allowed"]
    assert "R$ 960,00" in quoted.content and "R$ 240,00" in quoted.content
    assert "DUMMY-" not in quoted.content
    assert_no_financial_action(key)

    pending = SessionStore().read(key)["pending_payment_quote"]
    assert pending["method"] == "boleto"
    offer = pending["offer"]
    canonical = payment_quote.preview(offer, "boleto", natural=True, scope_id=5)
    assert quoted.content != canonical
    requested = HumanMessage(content="20%", id=offer["source_message_id"])
    accepted = HumanMessage(content="Aceito", id="customer-acceptance")

    def confirms(shown, source=requested):
        return payment_quote.confirmed_quote(
            [source, shown, accepted], accepted.id, pending, natural=True, scope_id=5
        )

    assert confirms(quoted)
    assert not confirms(
        quoted.model_copy(
            update={"content": quoted.content.replace("960,00", "900,00")}
        )
    )
    assert not confirms(
        quoted.model_copy(
            update={"content": "Garanto uma condição melhor.\n\n" + quoted.content}
        )
    )
    assert not confirms(quoted, requested.model_copy(update={"id": "another-request"}))

    result = turn("Aceito")
    assert "DUMMY-BOLETO-" in result.content
    state = SessionStore().read(key)
    assert len(state["agreements"]) == len(state["payments"]) == 1
    assert not state["deliveries"]
    assert next(iter(state["agreements"].values()))["negotiated_amount"] == "960.00"
    assert choose_style.call_count >= 2
    assert model.calls == 0


def test_repeated_style_returns_only_the_validated_reply(setup, monkeypatch):
    choose_style = Mock(return_value="pratico")
    monkeypatch.setattr(negotiation_presentation, "choose_style", choose_style)
    model = CountingModel(responses=[say("unexpected model call")])
    key = "conversation-pilot-repetition"
    turn = setup(
        days=60,
        policy=baseline.PRINCIPAL_DEMO_POLICY,
        principal_demo=True,
        conversation_pilot=True,
    )(key, model, optimize=True)
    assert turn("Quero a vista").content.startswith("Certo.")
    reply = turn("Boleto")
    assert "pratico" not in choose_style.call_args.kwargs["allowed"]
    assert "negotiation_style" not in reply.additional_kwargs
    assert reply.content.startswith("Nesta simulação")
    assert "R$ 1.200,00" in reply.content
    assert_no_financial_action(key)
    assert model.calls == 0


def test_fastcollect_free_text_accepts_the_displayed_cash_discount(setup, monkeypatch):
    classify = Mock(return_value="ACEITE")
    monkeypatch.setattr(negotiation_presentation, "_generate", classify)
    key = "fastcollect-free-text-discount"
    model = CountingModel(responses=[say("unexpected model call")])
    turn = setup(days=60, policy=baseline.PRINCIPAL_DEMO_POLICY, principal_demo=True)(
        key, model, optimize=True
    )

    quote = turn("Consigo 20% de desconto à vista no boleto?")
    assert "R$ 960,00" in quote.content
    assert_no_financial_action(key)
    result = turn("Topo")
    assert "DUMMY-BOLETO-" in result.content
    session = SessionStore().read(key)
    (agreement,) = session["agreements"].values()
    assert agreement["offer_id"] == quote.additional_kwargs["payment_quote_id"]
    assert agreement["negotiated_amount"] == "960.00"
    assert len(session["payments"]) == 1
    assert not session["deliveries"]
    assert model.calls == 0
    classify.assert_called_once()


@pytest.mark.parametrize("style", [None, "Garanto um desconto de 100%", TimeoutError()])
def test_conversation_pilot_falls_back_to_the_validated_quote(
    setup, monkeypatch, style
):
    if isinstance(style, Exception):
        choose_style = Mock(side_effect=style)
    else:
        choose_style = Mock(return_value=style)
    monkeypatch.setattr(negotiation_presentation, "choose_style", choose_style)
    model = CountingModel(responses=[say("unexpected model call")])
    key = "conversation-pilot-fallback"
    turn = setup(
        days=60,
        policy=baseline.PRINCIPAL_DEMO_POLICY,
        principal_demo=True,
        conversation_pilot=True,
    )(key, model, optimize=True)
    quote = turn("Consigo 20% de desconto à vista no boleto?")
    pending = SessionStore().read(key)["pending_payment_quote"]
    assert quote.content == payment_quote.preview(
        pending["offer"], "boleto", natural=True, scope_id=5
    )
    assert "negotiation_style" not in quote.additional_kwargs
    assert_no_financial_action(key)
    assert choose_style.call_count == 1
    assert model.calls == 0


@pytest.mark.parametrize(("scope", "pilot"), [(8, True), (5, False)])
def test_conversation_pilot_is_opt_in_and_confined_to_its_portfolio(
    setup, monkeypatch, scope, pilot
):
    choose_style = Mock(return_value="orientar")
    monkeypatch.setattr(negotiation_presentation, "choose_style", choose_style)
    model = CountingModel(responses=[say("unexpected model call")])
    key = "conversation-pilot-isolation"
    turn = setup(scope=scope, conversation_pilot=pilot)(key, model, optimize=True)
    reply = turn("Quero a vista")
    assert reply.content == "Para pagar à vista, você prefere Pix ou boleto?"
    assert "negotiation_style" not in reply.additional_kwargs
    assert_no_financial_action(key)
    choose_style.assert_not_called()
    assert model.calls == 0


def test_conversation_stream_contains_only_the_presented_reply(monkeypatch):
    style_model = CountingModel(responses=[say("orientar")])
    monkeypatch.setattr(
        negotiation_presentation,
        "routes_for_context",
        lambda context: ({"model": style_model}, None),
    )
    session = {
        "portfolio_scope_id": 5,
        "portfolio_tenant_id": "synthetic",
        "name_context": {"provided": True, "source": "form"},
        "identity_verified": True,
    }
    canonical = "O boleto à vista fica em R$ 960,00. Quer seguir com esse valor?"

    class PresentationTurn(AgentMiddleware):
        @hook_config(can_jump_to=["end"])
        def before_model(self, state, runtime):
            text, style = negotiation_presentation.compose(
                runtime, session, "20%", canonical, stage="quote"
            )
            assert style == "orientar"
            return {"jump_to": "end", "messages": [AIMessage(content=text)]}

    graph = create_agent(
        model=CountingModel(responses=[say("unexpected model call")]),
        middleware=[PresentationTurn()],
    )
    events = graph.stream(
        {"messages": [HumanMessage(content="20%")]},
        stream_mode="messages",
        context={
            "fastcollect_conversation_pilot": True,
            "portfolio_context": {"scope_id": 5, "tenant_id": "synthetic"},
        },
    )
    assert [message.content for message, _ in events] == [
        negotiation_presentation.render(canonical, "orientar", stage="quote")
    ]
