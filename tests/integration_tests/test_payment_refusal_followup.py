"""Real transitions after a policy denial with a scripted, observable chat model."""

import json
import re

import pytest
from langchain.agents import create_agent
from langchain_core.messages import AIMessage, HumanMessage
from langgraph.checkpoint.memory import InMemorySaver

from simple_agent.services.session_store import SessionStore
from simple_agent.tool_middleware import direct_reply, payment_confirmation
from simple_agent.tools.payment_tools import generate_payment_offer
from tests.unit_tests.test_direct_replies import CountingModel
from tests.unit_tests.test_offer_scenarios import prepared
from tests.unit_tests.test_pilot_journeys import PATH


def quote_request(ident, **terms):
    return AIMessage(
        content="",
        tool_calls=[
            {
                "id": ident,
                "name": "generate_payment_offer",
                "args": {
                    "payment_type": "cash",
                    "method": "pix",
                    "policy_path": PATH,
                    **terms,
                },
            }
        ],
    )


@pytest.mark.parametrize("next_topic", ["different_payment", "faq"])
def test_refused_quote_only_reopens_for_a_specific_request(isolated, next_topic):
    rt = prepared(isolated, "refusal-journey")
    normal_reply = (
        quote_request("new-terms")
        if next_topic == "different_payment"
        else AIMessage(content="Para horários, consulte o canal de atendimento.")
    )
    model = CountingModel(
        responses=[
            quote_request("denied", discount_percentage="90"),
            normal_reply,
            AIMessage(content="Continuamos falando do horário de atendimento."),
        ]
    )
    graph = create_agent(
        model=model,
        tools=[generate_payment_offer],
        middleware=[payment_confirmation, direct_reply],
        checkpointer=InMemorySaver(),
    )

    def turn(content):
        return graph.invoke({"messages": [HumanMessage(content=content)]}, rt.config)[
            "messages"
        ]

    messages = turn("Quero 90% de desconto à vista no Pix.")
    denied = json.loads(messages[-2].content)
    assert denied["reason"] == "policy_terms_exceeded"
    assert messages[-1].additional_kwargs["payment_quote_refused"]
    assert model.calls == 1

    # Exercise both the initial denial and a refusal after an attempted acceptance.
    if next_topic == "faq":
        messages = turn("Confirmo o acordo.")
        refused_acceptance = messages[-1]
        assert refused_acceptance.additional_kwargs["payment_quote_refused"]
        assert model.calls == 1
    for content in [
        "E se eu prosseguir assim, dá para resolver?",
        [{"type": "text", "text": "Sim"}],
        "Quais as minhas opções?",
        "E agora?",
        "Pode prosseguir?",
        "Dá para continuar assim?",
        "Posso seguir com a proposta?",
    ]:
        previous_length = len(messages)
        messages = turn(content)
        reply = messages[-1]
        assert reply.additional_kwargs.get("payment_quote_refused") is True
        assert reply.additional_kwargs.get("deterministic_reply") is True
        assert model.calls == 1
        assert not any(m.type == "tool" for m in messages[previous_length:])
        assert not re.search(r"\d|R\$|%|e-?mail|parcel", reply.content, re.I)
    state = SessionStore().read("refusal-journey")
    assert not any(state[k] for k in ("offers", "agreements", "payments", "deliveries"))

    if next_topic == "different_payment":
        messages = turn("Simule à vista no Pix sem desconto.")
        assert json.loads(messages[-2].content)["simulated"]
        assert messages[-1].additional_kwargs["payment_quote_id"]
    else:
        messages = turn("Qual é o horário de atendimento?")
        assert messages[-1].content == normal_reply.content
        assert not messages[-1].additional_kwargs.get("payment_quote_refused")
        assert model.calls == 2
        messages = turn("Sim")
        assert messages[-1].content == "Continuamos falando do horário de atendimento."
    assert model.calls == (2 if next_topic == "different_payment" else 3)
    state = SessionStore().read("refusal-journey")
    assert not any(state[k] for k in ("offers", "agreements", "payments", "deliveries"))
