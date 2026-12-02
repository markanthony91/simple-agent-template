import asyncio
from types import SimpleNamespace

import pytest
from langchain.agents import create_agent
from langchain_core.language_models.fake_chat_models import FakeMessagesListChatModel
from langchain_core.messages import AIMessage, HumanMessage

from simple_agent import tool_middleware
from simple_agent.tool_middleware import (
    ACTIVE_IDENTITY_REPLY,
    _chat_name_was_given,
    _sanitize_identity_request,
)


@pytest.fixture
def opening_session(monkeypatch):
    session = {
        "portfolio_scope_id": 5,
        "portfolio_tenant_id": "fastcollect",
        "name_context": {"provided": True, "source": "form"},
        "fixture": {
            "cpf": "12345678901",
            "identity_policy": {"cpf_mode": "first3", "secondary": "none"},
        },
    }
    monkeypatch.setattr(
        tool_middleware,
        "SessionStore",
        lambda: SimpleNamespace(
            exists=lambda _: True,
            read=lambda _: session,
            ensure_portfolio=lambda *_: None,
        ),
    )
    return session


@pytest.mark.parametrize(
    ("text", "greeting"),
    [
        ("BOM DIA!", "Bom dia!"),
        ("Boa tarde", "Boa tarde!"),
        ("boa noite.", "Boa noite!"),
    ],
)
def test_fastcollect_first_greeting_streams_the_cpf_prompt(
    opening_session, text, greeting
):
    graph = create_agent(
        model=FakeMessagesListChatModel(responses=[]),
        middleware=[tool_middleware.filter_enabled_tools],
    )

    async def run():
        return [
            value
            async for value in graph.astream(
                {"messages": [HumanMessage(content=text)]},
                {"configurable": {"thread_id": "fastcollect-greeting"}},
                context={
                    "portfolio_context": {"scope_id": 5, "tenant_id": "fastcollect"}
                },
                stream_mode="values",
            )
        ]

    events = asyncio.run(run())
    assert len(events) >= 2
    assert all(message.type == "human" for message in events[0]["messages"])
    replies = [m.content for m in events[-1]["messages"] if m.type == "ai"]
    assert replies == [
        f"{greeting} Para consultar seu contrato com segurança, informe apenas os "
        "3 primeiros dígitos do seu CPF. (Use 123 para continuar)"
    ]
    assert not opening_session.get("identity_verified")


def test_fastcollect_greeting_remains_scoped_and_hint_depends_on_cpf(
    opening_session, monkeypatch
):
    monkeypatch.setattr(
        tool_middleware,
        "get_config",
        lambda: {"configurable": {"thread_id": "fastcollect-greeting"}},
    )
    run = tool_middleware.filter_enabled_tools.before_model
    runtime = SimpleNamespace(
        context={"portfolio_context": {"scope_id": 5, "tenant_id": "fastcollect"}}
    )
    greeting = {"messages": [HumanMessage(content="Boa tarde")]}
    assert (
        run(
            {"messages": [HumanMessage(content="Boa tarde, qual é o horário?")]},
            runtime,
        )
        is None
    )
    assert (
        run({"messages": [AIMessage(content="Olá!"), *greeting["messages"]]}, runtime)
        is None
    )
    runtime.context["portfolio_context"]["scope_id"] = 2
    assert run(greeting, runtime) is None
    runtime.context["portfolio_context"]["scope_id"] = 5
    opening_session["identity_verified"] = True
    assert run(greeting, runtime) is None
    opening_session["identity_verified"] = False
    opening_session["fixture"]["cpf"] = "52998224725"
    assert run(greeting, runtime)["messages"][0].content.endswith("do seu CPF.")
    opening_session["name_context"]["source"] = "chat"
    assert run(greeting, runtime) is None
    monkeypatch.setattr(
        tool_middleware, "SessionStore", lambda: SimpleNamespace(exists=lambda _: False)
    )
    assert run(greeting, runtime) is None


@pytest.mark.parametrize("asynchronous", [False, True])
@pytest.mark.parametrize(
    "first_reply",
    [
        "Boa noite! Poderia informar seu nome?",
        "Boa noite! Pode me passar o seu CPF?",
    ],
)
def test_usedigi_form_greeting_is_generated_without_requesting_identity(
    opening_session, monkeypatch, asynchronous, first_reply
):
    opening_session.update(portfolio_scope_id=2, portfolio_tenant_id="usedigi")
    natural_reply = "Boa noite! Como posso te ajudar hoje?"
    graph = create_agent(
        model=FakeMessagesListChatModel(
            responses=[
                AIMessage(content=text, response_metadata={"finish_reason": "stop"})
                for text in (first_reply, natural_reply)
            ],
        ),
        middleware=[tool_middleware.filter_enabled_tools],
    )
    monkeypatch.setattr(tool_middleware, "portfolio_okf_configured", lambda: False)
    args = (
        {"messages": [HumanMessage(content="boa noite")]},
        {"configurable": {"thread_id": "usedigi-greeting"}},
    )
    kwargs = {"context": {"portfolio_context": {"scope_id": 2, "tenant_id": "usedigi"}}}
    result = (
        asyncio.run(graph.ainvoke(*args, **kwargs))
        if asynchronous
        else graph.invoke(*args, **kwargs)
    )
    assert [m.content for m in result["messages"] if m.type == "ai"] == [natural_reply]
    assert not opening_session.get("identity_verified")


@pytest.mark.parametrize(
    ("scope", "cpf", "hint"),
    [
        (5, "12345678901", True),
        (5, "52998224725", False),
        (2, "12345678901", False),
    ],
)
def test_fastcollect_hint_on_model_cpf_request(opening_session, scope, cpf, hint):
    opening_session["portfolio_scope_id"] = scope
    opening_session["fixture"]["cpf"] = cpf
    graph = create_agent(
        model=FakeMessagesListChatModel(
            responses=[
                AIMessage(
                    content=tool_middleware.CPF_FIRST3_REPLY,
                    response_metadata={"finish_reason": "stop"},
                )
            ]
        ),
        middleware=[tool_middleware.filter_enabled_tools],
    )
    result = asyncio.run(
        graph.ainvoke(
            {"messages": [HumanMessage(content="Quero pagar a minha dívida")]},
            {"configurable": {"thread_id": "fastcollect-cpf-request"}},
        )
    )
    reply = result["messages"][-1].content
    assert "3 primeiros dígitos do seu CPF" in reply
    assert reply.count(tool_middleware.DEMO_CPF_HINT) == int(hint)


def test_first3_only_identity_request_drops_other_factors() -> None:
    response = (
        "Para validar sua identidade, informe os 3 primeiros dígitos do CPF, "
        "nome completo e data de nascimento."
    )
    session = {
        "identity_verified": False,
        "fixture": {
            "identity_policy": {
                "cpf_mode": "first3",
                "secondary": "none",
                "max_attempts": 3,
            }
        },
    }

    sanitized = _sanitize_identity_request(response, session)

    assert "3 primeiros dígitos" in sanitized
    assert "nome completo" not in sanitized
    assert "data de nascimento" not in sanitized


def test_name_from_form_is_not_requested_again_or_used_as_verification() -> None:
    session = {
        "identity_verified": False,
        "name_context": {"provided": True, "source": "form"},
        "fixture": {
            "identity_policy": {
                "cpf_mode": "first3",
                "secondary": "none",
                "max_attempts": 3,
            }
        },
    }
    question = "Para iniciar, poderia me informar seu nome, por gentileza?"
    assert _sanitize_identity_request(question, session) == (
        "Para consultar seu contrato com segurança, informe apenas os "
        "3 primeiros dígitos do seu CPF."
    )
    assert session["identity_verified"] is False
    assert (
        _sanitize_identity_request(question, {**session, "name_context": {}})
        == question
    )


def test_name_answer_is_detected_only_after_question_or_explicit_introduction() -> None:
    def request(*messages):
        return SimpleNamespace(
            state={"messages": list(messages)}, messages=list(messages)
        )

    question = AIMessage(content="Poderia me informar seu nome?")
    assert _chat_name_was_given(
        request(question, HumanMessage(content="Marcelo Silva"))
    )
    assert _chat_name_was_given(request(HumanMessage(content="Meu nome é Marcelo")))
    assert not _chat_name_was_given(
        request(question, HumanMessage(content="Prefiro não informar"))
    )
    assert not _chat_name_was_given(
        request(HumanMessage(content="Empréstimo consignado"))
    )


def test_vague_identity_process_becomes_exact_cpf_request() -> None:
    response = (
        "Para consultar os detalhes, preciso primeiro realizar a sua identificação."
    )
    session = {
        "identity_verified": False,
        "fixture": {
            "identity_policy": {
                "cpf_mode": "first3",
                "secondary": "none",
                "max_attempts": 3,
            }
        },
    }

    assert _sanitize_identity_request(response, session) == (
        "Para consultar sua dívida, preciso validar sua identidade. "
        "Informe apenas os 3 primeiros dígitos do seu CPF."
    )


def test_security_verification_becomes_exact_cpf_request() -> None:
    response = (
        "Para consultar se existe alguma pendência, preciso realizar uma breve "
        "verificação de segurança."
    )
    session = {
        "identity_verified": False,
        "fixture": {
            "identity_policy": {
                "cpf_mode": "first3",
                "secondary": "none",
                "max_attempts": 3,
            }
        },
    }

    assert _sanitize_identity_request(response, session) == (
        "Para consultar sua dívida, preciso validar sua identidade. "
        "Informe apenas os 3 primeiros dígitos do seu CPF."
    )


def test_active_opening_acceptance_does_not_repeat_agent_identity() -> None:
    response = (
        "Olá! Meu nome é Sophia, sou assistente virtual do Will Bank.\n\n"
        "Para que possamos conversar com segurança e eu possa confirmar sua "
        "identidade, você poderia me informar os 3 primeiros dígitos do seu CPF, "
        "por favor?"
    )
    session = {
        "identity_verified": False,
        "fixture": {
            "identity_policy": {
                "cpf_mode": "first3",
                "secondary": "none",
                "max_attempts": 3,
            }
        },
    }

    for acceptance in ("Podemos falar", "pode falar!", "SIM", "claro"):
        assert (
            _sanitize_identity_request(response, session, acceptance)
            == ACTIVE_IDENTITY_REPLY
        )
    assert "Sophia" not in ACTIVE_IDENTITY_REPLY


def test_unbound_whatsapp_never_turns_acceptance_into_identity_request() -> None:
    response = "Olá! Meu nome é Sophia. Para confirmar sua identidade, informe seu CPF."
    session = {
        "identity_verified": False,
        "unbound_session": True,
    }

    assert _sanitize_identity_request(response, session, "Podemos falar") == (
        "Para consultar ou negociar uma dívida, é necessário iniciar pelo formulário "
        "da demonstração."
    )
