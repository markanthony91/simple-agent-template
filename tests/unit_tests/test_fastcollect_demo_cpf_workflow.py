from langchain.agents import create_agent
from langchain_core.language_models.fake_chat_models import FakeMessagesListChatModel
from langchain_core.messages import AIMessage, HumanMessage
from langchain_core.outputs import ChatGeneration, ChatResult
from langgraph.checkpoint.memory import InMemorySaver
import pytest

from simple_agent import tool_middleware
from simple_agent.services.identity_policy import fastcollect_demo_cpf_step
from simple_agent.services.session_store import SessionStore
from simple_agent.tools.collection_tools import verify_and_get_customer
from simple_agent.tools.payment_tools import (
    generate_payment_offer,
    send_payment_instruction_for_session,
)


CPF_REQUEST = "Informe os três primeiros dígitos do seu CPF, como por exemplo 123."
LEGACY_CPF_REQUEST = "Para continuar, informe três números fictícios, como 123."
CONDITION = (
    "Posso fazer em três pagamentos de R$ 400,00 por boleto. Podemos seguir assim?"
)
SUMMARY = "Você escolheu três pagamentos de R$ 400,00 por boleto."


@pytest.mark.parametrize("challenge", [CPF_REQUEST, LEGACY_CPF_REQUEST])
@pytest.mark.parametrize("digits", ["000", "007", "123", "999"])
def test_demo_cpf_is_consumed_once_only_after_the_request(
    tmp_path,
    monkeypatch,
    challenge,
    digits,
):
    sessions = SessionStore(tmp_path)
    key = "cpf-stage"
    sessions.ensure_unbound(key, 5, "fastcollect")
    with sessions.transaction(key) as state:
        state.update(
            portfolio_scope_id=5,
            portfolio_tenant_id="fastcollect",
            fastcollect_demo_cpf_step="not_requested",
            fastcollect_demo_display_name="CLIENTE",
        )
    monkeypatch.setattr(tool_middleware, "SessionStore", lambda: sessions)
    model_replies = (
        "Como posso te ajudar com o pagamento?",
        challenge,
        CPF_REQUEST,
        CPF_REQUEST,
        CPF_REQUEST,
        CPF_REQUEST,
        CONDITION,
        tool_middleware.ACTIVE_IDENTITY_REPLY,
        SUMMARY,
        tool_middleware.ACTIVE_IDENTITY_REPLY,
        tool_middleware.ACTIVE_IDENTITY_REPLY,
    )
    replies = iter(model_replies)

    class DemoModel(FakeMessagesListChatModel):
        def _generate(self, messages, stop=None, run_manager=None, **kwargs):
            message = AIMessage(
                content=next(replies),
                response_metadata={"finish_reason": "stop"},
            )
            return ChatResult(generations=[ChatGeneration(message=message)])

    graph = create_agent(
        model=DemoModel(responses=[]),
        tools=[verify_and_get_customer, generate_payment_offer],
        middleware=[
            tool_middleware.filter_enabled_tools,
            tool_middleware.payment_confirmation,
        ],
        checkpointer=InMemorySaver(),
    )
    context = {"portfolio_context": {"scope_id": 5, "tenant_id": "fastcollect"}}
    config = {"configurable": {"thread_id": key}}

    def send(text):
        return graph.invoke(
            {"messages": [HumanMessage(content=text)]},
            config,
            context=context,
        )["messages"][-1].content

    assert send(digits) == model_replies[0]
    assert sessions.read(key)["fastcollect_demo_cpf_step"] == "not_requested"
    assert send("Quero parcelar") == challenge
    assert sessions.read(key)["fastcollect_demo_cpf_step"] == "awaiting"
    for invalid in ("12", "1234", "00 7"):
        assert send(invalid) == tool_middleware.DEMO_CPF_REPROMPT
        assert sessions.read(key)["fastcollect_demo_cpf_step"] == "awaiting"
    assert send("abc") == CPF_REQUEST
    assert sessions.read(key)["fastcollect_demo_cpf_step"] == "awaiting"
    assert send(digits) == CONDITION
    assert sessions.read(key)["fastcollect_demo_cpf_step"] == "completed"
    events = list(
        graph.stream(
            {"messages": [HumanMessage(content="sim")]},
            config,
            context=context,
            stream_mode=["messages", "values"],
        )
    )
    assert events[-1][1]["messages"][-1].content == SUMMARY
    assert all(
        "CPF" not in event[0].content
        for mode, event in events
        if mode == "messages" and event[0].type in {"ai", "AIMessageChunk"}
    )
    assert "CPF" not in send("sim")
    state = sessions.read(key)
    assert state["fastcollect_demo_cpf_step"] == "completed"
    assert state["identity_verified"] is False
    assert state["offers"] == state["payments"] == state["deliveries"] == {}
    assert "fixture" not in state
    with pytest.raises(PermissionError, match="demo_scope_mismatch"):
        graph.invoke({"messages": [HumanMessage(content="sim")]}, config, context={})
    from simple_agent.tools import payment_tools

    monkeypatch.setattr(payment_tools, "SessionStore", lambda: sessions)
    assert send_payment_instruction_for_session(
        key,
        "placeholder",
        "demo@example.test",
        "demo@example.test",
    ) == {"sent": False, "reason": "identity_verification_required"}


@pytest.mark.parametrize(
    "scope,unbound,step",
    [
        (2, True, "awaiting"),
        (5, False, "awaiting"),
        (5, True, None),
        (5, True, "other"),
    ],
)
def test_other_sessions_do_not_get_a_demo_cpf_step(scope, unbound, step):
    state = {
        "portfolio_scope_id": scope,
        "unbound_session": unbound,
        "fastcollect_demo_cpf_step": step,
    }
    assert fastcollect_demo_cpf_step(state) is None
