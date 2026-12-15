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
        ("Oi", "Oi!"),
        ("BOM DIA!", "Bom dia!"),
        ("Boa tarde", "Boa tarde!"),
        ("boa noite.", "Boa noite!"),
    ],
)
def test_fastcollect_first_greeting_streams_only_the_open_reply(
    opening_session, text, greeting, monkeypatch
):
    natural_reply = f"{greeting} Como posso ajudar?"
    graph = create_agent(
        model=FakeMessagesListChatModel(
            responses=[
                AIMessage(content=content, response_metadata={"finish_reason": "stop"})
                for content in (tool_middleware.CPF_FIRST3_REPLY, natural_reply)
            ],
        ),
        middleware=[tool_middleware.filter_enabled_tools],
    )
    monkeypatch.setattr(tool_middleware, "portfolio_okf_configured", lambda: False)

    async def run():
        replies = []
        async for mode, event in graph.astream(
            {"messages": [HumanMessage(content=text)]},
            {"configurable": {"thread_id": "fastcollect-greeting"}},
            context={"portfolio_context": {"scope_id": 5, "tenant_id": "fastcollect"}},
            stream_mode=["messages", "values"],
        ):
            messages = [event[0]] if mode == "messages" else event["messages"]
            replies.extend(
                m.content for m in messages if m.type in {"ai", "AIMessageChunk"}
            )
        return replies

    replies = asyncio.run(run())
    assert replies and set(replies) == {natural_reply}
    assert not opening_session.get("identity_verified")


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
@pytest.mark.parametrize(
    "text", ["Quero pagar a minha dívida", "Oi, quero consultar meu contrato"]
)
def test_fastcollect_hint_on_model_cpf_request(opening_session, scope, cpf, hint, text):
    tenant = "fastcollect" if scope == 5 else "usedigi"
    opening_session.update(portfolio_scope_id=scope, portfolio_tenant_id=tenant)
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
            {"messages": [HumanMessage(content=text)]},
            {"configurable": {"thread_id": "fastcollect-cpf-request"}},
            context={"portfolio_context": {"scope_id": scope, "tenant_id": tenant}},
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


OPENING = """```opening-greeting
{{greeting}}, {{customer_first_name}}!

Tudo bem? É um prazer falar com você! Como posso te ajudar hoje?
```"""


@pytest.mark.parametrize(
    "hour,expected",
    [
        (4, "Boa noite"),
        (5, "Bom dia"),
        (11, "Bom dia"),
        (12, "Boa tarde"),
        (17, "Boa tarde"),
        (18, "Boa noite"),
    ],
)
@pytest.mark.parametrize("breaks", [1, 2, 3])
def test_workflow_greeting_uses_local_time_and_preserves_breaks(
    opening_session, monkeypatch, hour, expected, breaks
):
    from datetime import datetime
    from simple_agent.prompt_loader import load_agent_prompt

    class Clock(datetime):
        @classmethod
        def now(cls, tz):
            assert tz.key == "America/Sao_Paulo"
            return datetime(2026, 12, 15, hour, 0, tzinfo=tz)

    monkeypatch.setattr(tool_middleware, "datetime", Clock)
    doc = OPENING.replace("\n\n", "\n" * breaks)
    assert load_agent_prompt(workflow="Etapa 2\n" + doc) == load_agent_prompt(
        workflow="Etapa 2"
    )
    msg = _first_turn(opening_session, monkeypatch, doc, asynchronous=(hour % 2 == 0))
    assert (
        msg.content
        == f"{expected}, Luísa!"
        + "\n" * breaks
        + "Tudo bem? É um prazer falar com você! Como posso te ajudar hoje?"
    )
    assert msg.additional_kwargs["workflow_greeting"]
    assert msg.response_metadata["finish_reason"] == "stop"
    assert msg.additional_kwargs["deterministic_reply"] is True
    assert "response_audit" in msg.additional_kwargs
    assert not opening_session.get("identity_verified")


def _first_turn(
    session,
    monkeypatch,
    doc,
    *,
    asynchronous=False,
    scope=2,
    text="bom dia",
    name="Luísa Rocha",
    reply="Resposta gerada.",
):
    tenant = "usedigi" if scope == 2 else "fastcollect"
    session.update(portfolio_scope_id=scope, portfolio_tenant_id=tenant)
    session["fixture"]["full_name"] = name
    monkeypatch.setattr(tool_middleware, "portfolio_okf_configured", lambda: False)
    graph = create_agent(
        model=FakeMessagesListChatModel(
            responses=[
                AIMessage(
                    content=reply,
                    response_metadata={"finish_reason": "stop"},
                )
            ]
        ),
        middleware=[tool_middleware.filter_enabled_tools],
    )
    args = (
        {"messages": [HumanMessage(content=text)]},
        {"configurable": {"thread_id": "workflow-greeting"}},
    )
    kwargs = {
        "context": {
            "active_workflow": doc,
            "portfolio_context": {"scope_id": scope, "tenant_id": tenant},
        }
    }
    result = (
        asyncio.run(graph.ainvoke(*args, **kwargs))
        if asynchronous
        else graph.invoke(*args, **kwargs)
    )
    assert len(result["messages"]) == 2
    return result["messages"][-1]


@pytest.mark.parametrize(
    "doc,other",
    [
        (OPENING, {"scope": 5}),
        (OPENING, {"text": "Olá, quero renegociar"}),
        (OPENING, {"text": "Quero parcelar"}),
        (OPENING, {"text": "boa  noite, quero parcelar"}),
        (OPENING, {"text": "boa  noite", "scope": 5}),
        (OPENING, {"name": ""}),
        (OPENING + "\n" + OPENING, {}),
        (OPENING.replace("Tudo bem?", "Informe seu CPF."), {}),
        (OPENING.replace("Tudo bem?", "Envie a sua senha."), {}),
        (OPENING.replace("Tudo bem?", "{{secret}}"), {}),
        (OPENING.replace("Tudo bem?", "R$ 500,00."), {}),
        (OPENING.replace("{{customer_first_name}}", "Ana"), {}),
        (OPENING.replace("\n\n", "\n" * 4), {}),
    ],
)
def test_greeting_fallback(opening_session, monkeypatch, doc, other):
    assert (
        _first_turn(opening_session, monkeypatch, doc, **other).content
        == "Resposta gerada."
    )


@pytest.mark.parametrize(
    "text", ["boa  noite", "Bom   dia!", "Boa\ttarde", "Boa\nnoite", "Oi, tudo  bem?"]
)
def test_usedigi_greeting_spacing(opening_session, monkeypatch, text):
    msg = _first_turn(opening_session, monkeypatch, OPENING, text=text)
    assert msg.additional_kwargs.get("workflow_greeting") is True
    assert "Luísa!\n\nTudo bem?" in msg.content
    assert not opening_session.get("identity_verified")


IDENTITY_REQUEST = """```identity-request
Posso te ajudar com isso, {{customer_first_name}}.
Para consultar sua dívida, preciso validar sua identidade. Informe apenas os 3 primeiros dígitos do seu CPF.
```"""


@pytest.fixture
def identity_request_session(opening_session):
    opening_session.update(portfolio_scope_id=2, portfolio_tenant_id="usedigi")
    opening_session["fixture"]["full_name"] = "Luísa Rocha"
    return opening_session


@pytest.mark.parametrize("separator", [" ", "\n", "\n\n", "\n\n\n"])
def test_identity_request_only_changes_spacing(identity_request_session, separator):
    from simple_agent.prompt_loader import load_agent_prompt

    doc = (
        IDENTITY_REQUEST.replace(".\nPara", "." + separator + "Para")
        .replace(". Informe", "." + separator + "Informe")
        .replace("\n", "\r\n")
    )
    assert load_agent_prompt(workflow="Etapa\n" + doc) == load_agent_prompt(
        workflow="Etapa"
    )
    context = {
        "portfolio_context": {"scope_id": 2, "tenant_id": "usedigi"},
        "active_workflow": doc,
    }
    assert tool_middleware._workflow_identity_request(
        SimpleNamespace(context=context), identity_request_session
    ) == separator.join(
        [
            "Posso te ajudar com isso, Luísa.",
            "Para consultar sua dívida, preciso validar sua identidade.",
            "Informe apenas os 3 primeiros dígitos do seu CPF.",
        ]
    )


@pytest.mark.parametrize(
    "doc,session_change,fixture_change",
    [
        ("", {}, {}),
        (IDENTITY_REQUEST + "\n" + IDENTITY_REQUEST, {}, {}),
        (IDENTITY_REQUEST.replace("3 primeiros", "4 primeiros"), {}, {}),
        (IDENTITY_REQUEST.replace(".\nPara", ".\n\n\n\nPara"), {}, {}),
        (IDENTITY_REQUEST.replace(".\nPara", ".Para"), {}, {}),
        (IDENTITY_REQUEST.replace("{{customer_first_name}}", "Luísa"), {}, {}),
        (IDENTITY_REQUEST.replace("CPF.", "CPF e a sua senha."), {}, {}),
        (IDENTITY_REQUEST, {"portfolio_tenant_id": "outro"}, {}),
        (IDENTITY_REQUEST, {"portfolio_scope_id": 5}, {}),
        (IDENTITY_REQUEST, {"identity_verified": True}, {}),
        (IDENTITY_REQUEST, {"unbound_session": True}, {}),
        (IDENTITY_REQUEST, {"name_context": {"provided": True, "source": "chat"}}, {}),
        (IDENTITY_REQUEST, {}, {"full_name": ""}),
        (IDENTITY_REQUEST, {}, {"full_name": "Luísa123"}),
        (
            IDENTITY_REQUEST,
            {},
            {"identity_policy": {"cpf_mode": "full", "secondary": "none"}},
        ),
        (
            IDENTITY_REQUEST,
            {},
            {"identity_policy": {"cpf_mode": "first3", "secondary": "birth_date"}},
        ),
    ],
)
def test_identity_layout_falls_back(
    identity_request_session, doc, session_change, fixture_change
):
    identity_request_session.update(session_change)
    identity_request_session["fixture"].update(fixture_change)
    context = {
        "portfolio_context": {"scope_id": 2, "tenant_id": "usedigi"},
        "active_workflow": doc,
    }
    assert (
        tool_middleware._workflow_identity_request(
            SimpleNamespace(context=context), identity_request_session
        )
        is None
    )


@pytest.mark.parametrize("async_mode", [False, True])
def test_identity_stream_exposes_only_final_request(
    identity_request_session, monkeypatch, async_mode
):
    from langchain_core.language_models.fake_chat_models import GenericFakeChatModel
    from langchain_core.messages import AIMessageChunk
    from langchain_core.outputs import ChatGenerationChunk
    from langchain_core.tools import tool
    from simple_agent.oss_runtime import _assistant_text_event, _with_delivery_segments

    class StreamingModel(GenericFakeChatModel):
        def bind_tools(self, *args, **kwargs):
            return self

        def _stream(self, *args, **kwargs):
            msg = next(self.messages)
            yield ChatGenerationChunk(message=AIMessageChunk(content=msg.content))
            yield ChatGenerationChunk(
                message=AIMessageChunk(
                    content="",
                    tool_calls=msg.tool_calls,
                    response_metadata=msg.response_metadata,
                    chunk_position="last",
                )
            )

    @tool
    def verify_and_get_customer() -> str:
        """Simulate a rejected verification."""
        return '{"verified":false}'

    model = StreamingModel(
        messages=iter(
            [
                AIMessage(
                    content="Posso te ajudar com isso, Luísa.",
                    tool_calls=[
                        {"name": "verify_and_get_customer", "args": {}, "id": "verify"}
                    ],
                    response_metadata={"finish_reason": "tool_calls"},
                ),
                AIMessage(
                    content="Informe seu CPF para consultar a sua dívida.",
                    response_metadata={"finish_reason": "stop"},
                ),
            ]
        )
    )
    monkeypatch.setattr(tool_middleware, "portfolio_okf_configured", lambda: False)
    graph = create_agent(
        model=model,
        tools=[verify_and_get_customer],
        middleware=[tool_middleware.filter_enabled_tools],
    )
    args = (
        {"messages": [HumanMessage(content="Quero consultar minha dívida")]},
        {"configurable": {"thread_id": "usedigi-identity"}},
    )
    kwargs = dict(
        context={
            "portfolio_context": {"scope_id": 2, "tenant_id": "usedigi"},
            "active_workflow": IDENTITY_REQUEST,
        },
        stream_mode=["messages", "values"],
    )

    async def events():
        return [ev async for ev in graph.astream(*args, **kwargs)]

    streamed = (
        asyncio.run(events()) if async_mode else list(graph.stream(*args, **kwargs))
    )
    replies = [
        ev[0]["content"]
        for mode, event in streamed
        if mode == "messages" and (ev := _assistant_text_event(event))
    ]
    expected = "Posso te ajudar com isso, Luísa.\nPara consultar sua dívida, preciso validar sua identidade. Informe apenas os 3 primeiros dígitos do seu CPF."
    assert replies == [expected]
    final = [event["messages"] for mode, event in streamed if mode == "values"][-1]
    assert final[1].tool_calls and final[1].content == ""
    assert final[-1].content == expected
    assert final[-1].additional_kwargs["deterministic_reply"]
    assert final[-1].additional_kwargs["workflow_identity_request"]
    wire = _with_delivery_segments({"messages": [final[-1].model_dump()]})
    assert "delivery_segments" not in wire["messages"][0]["additional_kwargs"]
    assert not identity_request_session.get("identity_verified")


@pytest.mark.parametrize(
    "question,reply,expected",
    [
        ("Podemos falar", "Informe seu CPF.", ACTIVE_IDENTITY_REPLY),
        (
            "Quero negociar",
            "Poderia informar seu nome?",
            tool_middleware.CPF_FIRST3_REPLY,
        ),
        ("Quais os canais?", "Atendimento pelo chat.", "Atendimento pelo chat."),
    ],
)
def test_identity_layout_preserves_other_replies(
    opening_session, monkeypatch, question, reply, expected
):
    msg = _first_turn(
        opening_session, monkeypatch, IDENTITY_REQUEST, text=question, reply=reply
    )
    assert msg.content == expected
    assert "workflow_identity_request" not in msg.additional_kwargs


@pytest.mark.parametrize("breaks", [1, 2, 3])
def test_identity_layout_without_tool_call(opening_session, monkeypatch, breaks):
    doc = IDENTITY_REQUEST.replace(".\nPara", "." + "\n" * breaks + "Para")
    msg = _first_turn(
        opening_session,
        monkeypatch,
        doc,
        text="Quero negociar",
        reply="Informe seu CPF.",
        name="Érica Santos",
    )
    assert (
        msg.content
        == "Posso te ajudar com isso, Érica."
        + "\n" * breaks
        + tool_middleware.CPF_CONSULTATION_REPLY
    )
    assert msg.additional_kwargs["workflow_identity_request"]
    assert msg.additional_kwargs["response_audit"]
    assert msg.response_metadata["finish_reason"] == "stop"


@pytest.mark.parametrize("separator", [" ", "\n", "\n\n", "\n\n\n"])
@pytest.mark.parametrize("extra", ["", " com segurança"])
def test_generated_cpf_intro_uses_only_workflow_spacing(
    opening_session, monkeypatch, separator, extra
):
    doc = IDENTITY_REQUEST.replace(".\nPara", "." + separator + "Para")
    question = (
        f"Para eu consultar seu contrato{extra}, "
        "você pode me passar os 3 primeiros dígitos do seu CPF?"
    )
    msg = _first_turn(
        opening_session,
        monkeypatch,
        doc,
        text="Quero consultar o meu contrato",
        reply="Claro, Luísa. " + question,
    )
    assert msg.content == "Claro, Luísa." + separator + question
    assert msg.additional_kwargs["workflow_identity_intro"]
    assert msg.additional_kwargs["deterministic_reply"]
    assert not msg.additional_kwargs.get("workflow_identity_request")
    assert not opening_session.get("identity_verified")


@pytest.mark.parametrize(
    "reply",
    [
        "Claro, Luísa. Como posso te ajudar?",
        "Claro, Luísa. Não é necessário passar os 3 primeiros dígitos do CPF.",
        "Claro, Luísa. Preciso dos 4 primeiros dígitos do seu CPF.",
        "Claro, Célia. Pode me passar os 3 primeiros dígitos do seu CPF?",
    ],
)
def test_identity_intro_does_not_reformat_unrelated_responses(
    opening_session, monkeypatch, reply
):
    msg = _first_turn(
        opening_session, monkeypatch, IDENTITY_REQUEST, text="Quero conversar", reply=reply
    )
    assert "workflow_identity_intro" not in msg.additional_kwargs
