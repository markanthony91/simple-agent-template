"""A simulation, even with complete payment terms, never authorizes issuance."""

from datetime import datetime, timedelta

import pytest
from langchain_core.messages import AIMessage, HumanMessage

from simple_agent.services.session_store import SessionStore
from simple_agent.tools import payment_tools
from simple_agent.tools.payment_tools import generate_payment_offer
from tests.support.payment_consent import reply_to_quote
from .test_collection_identity_gates import call
from .test_offer_scenarios import prepared
from .test_pilot_journeys import PATH, assert_no_financial_action

CASH = {"policy_path": PATH, "payment_type": "cash", "method": "pix"}


@pytest.mark.parametrize(
    "cash_choice,method_text",
    [
        ("Quero pagar à vista", "pix"),
        ("Quero pagar à vista", "Pix"),
        ("Quero pagar à vista", "PIX"),
        ("pagamento a vista", "boleto"),
        ("pagamento à vista", "Boleto"),
    ],
)
def test_fastcollect_cash_choice_closes_once_in_the_demo_chat(
    isolated, cash_choice, method_text
):
    rt = prepared(isolated)
    with SessionStore().transaction("matrix") as state:
        state.update(
            portfolio_scope_id=5, name_context={"provided": True, "source": "form"}
        )
    rt.state["messages"] = [
        HumanMessage(content=cash_choice, id="cash-choice"),
        AIMessage(content="Você prefere Pix ou boleto?"),
        HumanMessage(content=method_text, id="method-choice"),
    ]
    terms = {**CASH, "method": method_text.casefold()}
    result = call(generate_payment_offer, rt, **terms)
    assert result["created"] and result["payment"]["method"] == method_text.casefold()
    assert result["payment"]["is_simulation"]
    assert call(generate_payment_offer, rt, **terms) == result
    assert len(SessionStore().read("matrix")["agreements"]) == 1


@pytest.mark.parametrize(
    "scope,source,intent",
    [
        (2, "form", "À vista"),
        (5, "chat", "À vista"),
        (5, "form", "Só quero simular"),
        (5, "form", "Só quero simular à vista"),
    ],
)
def test_fastcollect_shortcut_cannot_confirm_a_simulation_or_another_channel(
    isolated, scope, source, intent
):
    rt = prepared(isolated)
    with SessionStore().transaction("matrix") as state:
        state.update(
            portfolio_scope_id=scope, name_context={"provided": True, "source": source}
        )
    rt.state["messages"] = [
        HumanMessage(content=intent, id="intent"),
        HumanMessage(content="À vista", id="cash-choice"),
        AIMessage(content="Você prefere Pix ou boleto?"),
        HumanMessage(content="Pix", id="method-choice"),
    ]
    result = call(generate_payment_offer, rt, **CASH)
    assert result["simulated"] and not result["created"]
    assert_no_financial_action("matrix")


def test_simulation_with_complete_terms_and_retries_only_issues_after_consent(isolated):
    rt = prepared(isolated)
    rt.state["messages"] = [
        HumanMessage(content="Só simule à vista no Pix sem desconto.", id="quote-turn")
    ]
    quote = call(generate_payment_offer, rt, **CASH)
    assert quote["simulated"] and not quote["created"]
    assert "agreement" not in quote and "payment" not in quote
    assert call(generate_payment_offer, rt, **CASH) == quote
    assert_no_financial_action("matrix")
    reply_to_quote(rt, quote)
    visible = rt.state["messages"][-2].content
    assert "DUMMY-" not in visible and "e-mail" not in visible.casefold()
    accepted = call(generate_payment_offer, rt, **CASH)
    assert (
        accepted["created"]
        and accepted["offer"]["offer_id"] == quote["offer"]["offer_id"]
    )
    assert accepted["payment"]["payment_code"].startswith("DUMMY-PIX-")
    assert call(generate_payment_offer, rt, **CASH) == accepted
    state = SessionStore().read("matrix")
    assert [
        len(state[k]) for k in ("offers", "agreements", "payments", "deliveries")
    ] == [1, 1, 1, 0]


@pytest.mark.parametrize(
    "scope,source,reply,created",
    [
        (5, "form", "Sim", True),
        (5, "chat", "Sim", False),
        (5, "form", "Confirmado", False),
        (2, "form", "Sim", True),
        (2, "chat", "Confirmado", True),
        (2, "form", "Combinado", True),
        (2, "form", "Eu aceito nessas condições", True),
        (2, "form", "Autorizo a proposta", True),
        (7, "form", "Sim", False),
        (7, "form", "Confirmado", False),
        (7, "form", "Autorizo a proposta", False),
    ],
)
def test_natural_acceptance_of_preexisting_quote_is_scoped(
    isolated, scope, source, reply, created
):
    rt = prepared(isolated)
    with SessionStore().transaction("matrix") as state:
        state.update(
            portfolio_scope_id=scope, name_context={"provided": True, "source": source}
        )
    quote = call(generate_payment_offer, rt, **CASH)
    # A conversation may still have the legacy quote text pinned in history.
    reply_to_quote(rt, quote, reply)
    result = call(generate_payment_offer, rt, **CASH)
    assert result["created"] is created
    if created:
        assert result["offer"]["offer_id"] == quote["offer"]["offer_id"]
    else:
        assert_no_financial_action("matrix")


@pytest.mark.parametrize("scope", [None, 2])
@pytest.mark.parametrize(
    "reply",
    [
        "Simule, por favor.",
        "Não aceito.",
        "Se eu disser confirmo o acordo, o que acontece?",
        "Confirmo o acordo se você der mais desconto.",
        "Prefiro PIX.",
        "Entendi.",
        "Ok!",
        "Não está confirmado.",
        "Confirmado, mas só se tiver desconto.",
        "Fechado?",
        "Concordo se puder ser em duas vezes.",
        "Autorizo, mas prefiro boleto.",
        "Eu aceito nessas condições?",
    ],
)
def test_conditional_negative_and_ambiguous_answers_leave_financial_state_empty(
    isolated, scope, reply
):
    rt = prepared(isolated)
    with SessionStore().transaction("matrix") as state:
        if scope is not None:
            state["portfolio_scope_id"] = scope
    quote = call(generate_payment_offer, rt, **CASH)
    reply_to_quote(rt, quote, reply)
    result = call(generate_payment_offer, rt, **CASH)
    assert result.get("created") is False
    assert_no_financial_action("matrix")


@pytest.mark.parametrize("scope,reply", [(None, "Aceito"), (2, "Confirmado")])
@pytest.mark.parametrize(
    "change",
    [
        "missing_preview",
        "missing_mark",
        "wrong_quote_id",
        "different_visible_total",
        "same_human_id",
        "missing_human_id",
        "different_method",
        "changed_balance",
    ],
)
def test_acceptance_requires_matching_shown_terms_and_a_new_turn(
    isolated, change, scope, reply
):
    rt = prepared(isolated)
    with SessionStore().transaction("matrix") as state:
        if scope is not None:
            state["portfolio_scope_id"] = scope
    quote = call(generate_payment_offer, rt, **CASH)
    reply_to_quote(rt, quote, reply)
    messages = rt.state["messages"]
    requested = dict(CASH)
    if change == "missing_preview":
        messages.pop(-2)
    elif change == "missing_mark":
        messages[-2] = AIMessage(content=messages[-2].content)
    elif change == "wrong_quote_id":
        messages[-2].additional_kwargs["payment_quote_id"] = "different"
    elif change == "different_visible_total":
        messages[-2].content = "Resumo: total de R$ 10,00."
    elif change == "same_human_id":
        messages[-1].id = messages[0].id
    elif change == "missing_human_id":
        messages[-1].id = None
    elif change == "different_method":
        requested["method"] = "boleto"
    elif change == "changed_balance":
        with SessionStore().transaction("matrix") as state:
            state["fixture"]["debt"]["current_amount"] = "900.00"
    result = call(generate_payment_offer, rt, **requested)
    assert not result["created"]
    assert_no_financial_action("matrix")


@pytest.mark.parametrize("scope,reply", [(None, "Aceito"), (2, "Confirmado")])
def test_expired_quote_must_be_presented_again_before_acceptance(
    isolated, monkeypatch, scope, reply
):
    rt = prepared(isolated)
    with SessionStore().transaction("matrix") as state:
        if scope is not None:
            state["portfolio_scope_id"] = scope
    quote = call(generate_payment_offer, rt, **CASH)
    reply_to_quote(rt, quote, reply)

    class AfterExpiry(datetime):
        @classmethod
        def now(cls, tz=None):
            return datetime.fromisoformat(quote["offer"]["expires_at"]) + timedelta(
                seconds=1
            )

    monkeypatch.setattr(payment_tools, "datetime", AfterExpiry)
    result = call(generate_payment_offer, rt, **CASH)
    assert result["simulated"] and not result["created"]
    assert result["offer"]["offer_id"] != quote["offer"]["offer_id"]
    assert_no_financial_action("matrix")


def test_consent_cannot_move_between_threads(isolated):
    first = prepared(isolated, "first")
    quote = call(generate_payment_offer, first, **CASH)
    reply_to_quote(first, quote)
    second = prepared(isolated, "second")
    second.state["messages"] = list(first.state["messages"])
    result = call(generate_payment_offer, second, **CASH)
    assert result["simulated"] and not result["created"]
    assert_no_financial_action("first")
    assert_no_financial_action("second")


def test_disabled_payment_tool_stays_disabled_after_matching_acceptance(isolated):
    from langchain.agents import create_agent
    from simple_agent.tool_middleware import direct_reply, payment_confirmation
    from .test_direct_replies import CountingModel

    rt = prepared(isolated)
    quote = call(generate_payment_offer, rt, **CASH)
    reply_to_quote(rt, quote)
    model = CountingModel(
        responses=[AIMessage(content="O pagamento está indisponível.")]
    )
    graph = create_agent(
        model=model,
        tools=[generate_payment_offer],
        middleware=[payment_confirmation, direct_reply],
    )
    result = graph.invoke(
        rt.state,
        rt.config,
        context={"allowed_tools": []},
    )
    assert model.calls == 1
    assert result["messages"][-1].content == "O pagamento está indisponível."
    assert_no_financial_action("matrix")


@pytest.mark.parametrize(
    "blocks,created",
    [
        ([{"type": "text", "text": "Confirmo o acordo."}], True),
        (
            [
                {"type": "text", "text": "Confirmo"},
                {"type": "text", "text": "o acordo."},
            ],
            True,
        ),
        (
            [
                {"type": "text", "text": "Confirmo o acordo."},
                {"type": "file", "file_id": "synthetic-attachment"},
            ],
            False,
        ),
        (
            [
                {"type": "text", "text": "Não"},
                {"type": "text", "text": "confirmo o acordo."},
            ],
            False,
        ),
    ],
)
def test_web_acceptance_requires_only_unconditional_text_blocks(
    isolated, blocks, created
):
    rt = prepared(isolated)
    quote = call(generate_payment_offer, rt, **CASH)
    reply_to_quote(rt, quote, reply=blocks)
    result = call(generate_payment_offer, rt, **CASH)
    assert result["created"] is created
    if created:
        assert result["offer"]["offer_id"] == quote["offer"]["offer_id"]
    else:
        assert_no_financial_action("matrix")
