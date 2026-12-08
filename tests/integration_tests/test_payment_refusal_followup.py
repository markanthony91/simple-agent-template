"""Real transitions after a policy denial with a scripted, observable chat model."""

import json
import re
from contextlib import nullcontext

import pytest
import yaml
from langchain.agents import create_agent
from langchain.agents.middleware import wrap_model_call
from langchain_core.messages import AIMessage, AIMessageChunk, HumanMessage
from langgraph.checkpoint.memory import InMemorySaver

from simple_agent import llm_fallback
from simple_agent.services.session_store import SessionStore
from simple_agent.tool_middleware import (
    direct_reply,
    filter_enabled_tools,
    payment_confirmation,
)
from simple_agent.tools.payment_tools import generate_payment_offer
from tests.unit_tests.test_direct_replies import CountingModel
from tests.unit_tests.test_modality_policy_contract import prepare
from tests.unit_tests.test_offer_scenarios import prepared
from tests.unit_tests.test_pilot_journeys import (
    PATH,
    read_policy,
    assert_no_financial_action,
)
from .test_mixed_portfolio_graph_journeys import ScriptedModel, say


class StreamingModel(ScriptedModel):
    def _stream(self, *args, **kwargs):
        for chunk in super()._stream(*args, **kwargs):
            if chunk.message.chunk_position == "last":
                chunk.message.response_metadata["finish_reason"] = "stop"
            yield chunk


def quote_request(ident, **terms):
    return AIMessage(
        content="",
        response_metadata={"finish_reason": "tool_calls"},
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


def conversation(rt, *responses, guard=False, context=None):
    model = CountingModel(responses=list(responses))
    graph = create_agent(
        model=model,
        tools=[generate_payment_offer],
        middleware=[
            *([filter_enabled_tools] if guard else []),
            payment_confirmation,
            direct_reply,
        ],
        checkpointer=InMemorySaver(),
    )

    def turn(content):
        return graph.invoke(
            {"messages": [HumanMessage(content=content)]}, rt.config, context=context
        )["messages"]

    return model, turn


@pytest.mark.parametrize(
    "acceptance",
    [
        "Aceito",
        "Sim",
        "CONFIRMADO!",
        "De acordo",
        "Fechado",
        "Pode seguir",
        "Combinado",
        "Concordo com a proposta",
        "Autorizo a proposta",
        "Eu aceito nessas condições",
        "Tá fechado",
    ],
)
def test_usedigi_quote_requests_confirmation_without_a_prescribed_phrase(
    isolated, acceptance
):
    key = "usedigi-quote-copy"
    rt = prepared(isolated, key)
    with SessionStore().transaction(key) as state:
        state.update(portfolio_scope_id=2, portfolio_tenant_id="usedigi")
    model, turn = conversation(
        rt,
        quote_request(
            "usedigi-preview",
            payment_type="installment",
            method="boleto",
            installments=3,
        ),
        context={"portfolio_context": {"scope_id": 2, "tenant_id": "usedigi"}},
    )
    shown = turn("Quero parcelar em três vezes no boleto.")
    quote = json.loads(shown[-2].content)
    assert quote["simulated"] and not quote["created"]
    assert "confirme esta proposta" in shown[-1].content
    assert "Confirmo o acordo" not in shown[-1].content
    assert_no_financial_action(key)

    accepted = turn(acceptance)
    result = json.loads(accepted[-2].content)
    assert (
        result["created"] and result["offer"]["offer_id"] == quote["offer"]["offer_id"]
    )
    assert result["payment"]["is_simulation"]
    assert model.calls == 1


@pytest.mark.parametrize(
    "method,acceptance", [("pix", "Pode seguir"), ("boleto", "Sim")]
)
def test_fastcollect_discount_question_uses_short_quote_and_natural_acceptance(
    isolated, method, acceptance
):
    key = "fastcollect-discount-question"
    rt = prepared(isolated, key)
    with SessionStore().transaction(key) as state:
        state.update(
            portfolio_scope_id=5, name_context={"provided": True, "source": "form"}
        )
        state["fixture"]["debt"]["current_amount"] = "1200.00"
    model, turn = conversation(
        rt,
        say("Você prefere Pix ou boleto?"),
        say("Posso verificar o desconto depois de saber o meio. Pix ou boleto?"),
        quote_request("discount-quote", method=method),
        guard=True,
    )
    # A previous choice of cash cannot authorize terms after a new discount question.
    turn("Quero pagar à vista")
    turn("a vista eu tenho desconto ?")
    quoted = turn(f"pode ser {method}")
    tool = json.loads(quoted[-2].content)
    assert not tool["created"] and tool["simulated"]
    assert "R$ 1.200,00" in quoted[-1].content
    assert "sem desconto. Quer seguir com esse valor?" in quoted[-1].content
    assert "Confirmo o acordo" not in quoted[-1].content
    assert "Resumo da sua negociação" not in quoted[-1].content
    assert_no_financial_action(key)

    accepted = turn(acceptance)
    result = json.loads(accepted[-2].content)
    assert (
        result["created"] and result["offer"]["offer_id"] == tool["offer"]["offer_id"]
    )
    assert result["payment"]["method"] == method and result["payment"]["is_simulation"]
    assert accepted[-1].content.count("Resumo da sua negociação") == 1
    assert model.calls == 3


@pytest.mark.parametrize("answer", ["Não", "Sim, se conseguir desconto"])
def test_fastcollect_installment_simulation_requires_unconditional_acceptance(
    isolated, answer
):
    key = "fastcollect-installment-simulation"
    rt = prepared(isolated, key)
    with SessionStore().transaction(key) as state:
        state.update(
            portfolio_scope_id=5, name_context={"provided": True, "source": "form"}
        )
    params = {"payment_type": "installment", "method": "boleto", "installments": 2}
    model, turn = conversation(
        rt, quote_request("simulated", **params), quote_request("attempted", **params)
    )
    messages = turn("Só simule em 2 vezes no boleto.")
    assert json.loads(messages[-2].content)["simulated"]
    assert "Quer seguir nessas condições?" in messages[-1].content
    assert "Confirmo o acordo" not in messages[-1].content
    assert_no_financial_action(key)

    rejected = turn(answer)
    assert_no_financial_action(key)
    if answer == "Não":
        assert "encerrar a negociação" in rejected[-1].content
        assert model.calls == 1
    else:
        assert json.loads(rejected[-2].content)["simulated"]
        assert model.calls == 2
        result = turn("Sim, pode prosseguir.")
        assert json.loads(result[-2].content)["created"]
        assert model.calls == 2


def test_fastcollect_unvalidated_model_reply_cannot_require_the_legacy_phrase(isolated):
    key = "fastcollect-block-legacy-phrase"
    rt = prepared(isolated, key)
    with SessionStore().transaction(key) as state:
        state.update(
            portfolio_scope_id=5, name_context={"provided": True, "source": "form"}
        )
    model, turn = conversation(
        rt, say("Para fechar, responda “Confirmo o acordo”."), guard=True
    )
    assert "Confirmo o acordo" not in turn("Quais as opções?")[-1].content
    assert model.calls == 1
    assert_no_financial_action(key)


@pytest.mark.parametrize(
    "premature_email",
    [
        None,
        "Você prefere receber a instrução de pagamento por e-mail?",
        "Poderia confirmar seu e-mail, por favor?",
    ],
)
def test_fastcollect_entry_acceptance_produces_the_final_summary_once(
    isolated, premature_email
):
    rt, _ = prepare(isolated, "fastcollect-entry", amount="1200.00", days=30)
    active_policy = isolated.bundle_root(isolated.active_bundle_id()) / PATH
    _, header, body = active_policy.read_text().split("---", 2)
    metadata = yaml.safe_load(header)
    metadata["negotiation"].update(
        down_payment={"allowed": True, "min_amount": "50.00"},
        installment_tiers=[
            {"min_days_overdue": 1, "max_days_overdue": None, "max_installments": 2},
        ],
    )
    active_policy.write_text("---\n" + yaml.safe_dump(metadata) + "---" + body)
    read_policy(rt)
    with SessionStore().transaction("fastcollect-entry") as state:
        state.update(
            portfolio_scope_id=5, name_context={"provided": True, "source": "form"}
        )
    terms = {"payment_type": "installment", "method": "boleto", "installments": 2}
    model, turn = conversation(
        rt,
        *([say(premature_email)] if premature_email else []),
        quote_request("needs-entry", **terms),
        guard=True,
    )
    entry = turn("Quero pagar parcelado no boleto.")[-1]
    assert "Você quer seguir com esse valor de entrada?" in entry.content
    assert "2 pagamentos via boleto" in entry.content
    assert "e-mail" not in entry.content
    assert_no_financial_action("fastcollect-entry")

    final = turn("Sim, consigo")
    assert json.loads(final[-2].content)["created"] is True
    assert final[-1].content.count("Resumo da sua negociação") == 1
    assert "DUMMY-BOLETO-" in final[-1].content
    assert final[-1].content.count("informe o e-mail") == 1
    assert "Confirmo o acordo" not in final[-1].content
    assert model.calls == (2 if premature_email else 1)


@pytest.mark.parametrize("days,limit", [(120, 2), (121, 4)])
def test_fastcollect_explains_active_installment_limit_and_only_quotes_valid_terms(
    isolated, days, limit
):
    rt, _ = prepare(isolated, "fastcollect-limit", amount="1200.00", days=days)
    active_policy = isolated.bundle_root(isolated.active_bundle_id()) / PATH
    _, header, body = active_policy.read_text().split("---", 2)
    metadata = yaml.safe_load(header)
    metadata["negotiation"].update(
        down_payment={"allowed": True, "min_amount": "50.00"},
        installment_tiers=[
            {"min_days_overdue": 1, "max_days_overdue": 120, "max_installments": 2},
            {"min_days_overdue": 121, "max_days_overdue": None, "max_installments": 4},
        ],
    )
    active_policy.write_text("---\n" + yaml.safe_dump(metadata) + "---" + body)
    read_policy(rt)
    with SessionStore().transaction("fastcollect-limit") as state:
        state["portfolio_scope_id"] = 5

    terms = {
        "payment_type": "installment",
        "method": "boleto",
        "down_payment_amount": "50.00",
    }
    model, turn = conversation(
        rt,
        quote_request("over-limit", installments=limit + 1, **terms),
        quote_request("valid-limit", installments=limit, **terms),
    )
    refused = turn("Quero parcelar com R$ 50,00 de entrada.")
    payload = json.loads(refused[-2].content)
    assert payload == {
        "created": False,
        "reason": "policy_terms_exceeded",
        "installment_limit": {"max_payments": limit, "entry_required": True},
    }
    assert f"{limit} pagamentos no total" in refused[-1].content
    assert "A entrada é o primeiro pagamento" in refused[-1].content
    assert_no_financial_action("fastcollect-limit")

    explanation = turn("E qual seria o limite?")[-1]
    assert model.calls == 1
    assert f"{limit} pagamentos no total" in explanation.content
    assert explanation.additional_kwargs["deterministic_reply"] is True

    quoted = turn(f"Quero {limit} pagamentos com entrada de R$ 50,00.")
    result = json.loads(quoted[-2].content)
    assert result["simulated"] is True and result["created"] is False
    assert result["offer"]["installments"] == limit
    assert result["offer"]["installment_schedule"][0] == "50.00"
    confirmation = (
        "Simulação. Para fechar nestas condições, responda “Confirmo o acordo”."
    )
    assert quoted[-1].content.count("Resumo da sua negociação") == 1
    assert quoted[-1].content.endswith(confirmation)
    assert_no_financial_action("fastcollect-limit")

    accepted = turn("Confirmo o acordo.")
    assert json.loads(accepted[-2].content)["created"] is True
    assert model.calls == 2


@pytest.mark.parametrize("next_topic", ["different_payment", "faq"])
def test_refused_quote_only_reopens_for_a_specific_request(isolated, next_topic):
    rt = prepared(isolated, "refusal-journey")
    normal_reply = (
        quote_request("new-terms")
        if next_topic == "different_payment"
        else AIMessage(content="Para horários, consulte o canal de atendimento.")
    )
    model, turn = conversation(
        rt,
        quote_request("denied", discount_percentage="90"),
        normal_reply,
        AIMessage(content="Continuamos falando do horário de atendimento."),
    )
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


def test_check_exact_terms_without_inviting_an_alternative(isolated):
    rt = prepared(isolated, "exact-terms")
    model, turn = conversation(rt, quote_request("exact", discount_percentage="90"))
    messages = turn(
        [
            {
                "type": "text",
                "text": "Simule à vista no Pix com exatamente 90% de desconto.",
            },
            {
                "type": "text",
                "text": "Se a política não permitir, diga isso. Não quero outra condição por enquanto.",
            },
        ]
    )
    outcomes = [json.loads(m.content) for m in messages if m.type == "tool"]
    assert [result["reason"] for result in outcomes] == ["policy_terms_exceeded"]
    assert model.calls == 1
    text = messages[-1].content.casefold()
    assert "política" in text
    assert not re.search(r"\?|outr[ao]|podemos|informe|confirme|r\$|e-?mail", text)
    previous_length = len(messages)
    messages = turn("Ok")
    assert model.calls == 1
    assert not any(m.type == "tool" for m in messages[previous_length:])
    assert not re.search(r"\?|outr[ao]|podemos|informe", messages[-1].content, re.I)
    state = SessionStore().read("exact-terms")
    assert not any(state[k] for k in ("offers", "agreements", "payments", "deliveries"))


@pytest.mark.parametrize(
    "refusal,next_topic",
    [
        ("Não quero outra condição por enquanto.", "different_payment"),
        ("Não, obrigada.", "faq"),
        ("Pode encerrar a negociação.", "different_payment"),
    ],
)
def test_decline_after_preview_and_resume_only_on_new_request(
    isolated, refusal, next_topic
):
    rt = prepared(isolated, "closed-quote")
    answer = "O atendimento funciona das 9h às 18h."
    fresh_response = (
        quote_request("requested-boleto", method="boleto")
        if next_topic == "different_payment"
        else AIMessage(content=answer)
    )
    model, turn = conversation(rt, quote_request("first-pix"), fresh_response)
    messages = turn("Simule à vista no Pix sem desconto.")
    assert json.loads(messages[-2].content)["simulated"]
    previous_length = len(messages)
    messages = turn(refusal)
    assert model.calls == 1
    assert not any(m.type == "tool" for m in messages[previous_length:])
    assert messages[-1].content.strip()
    assert not re.search(r"\?|outr[ao]|podemos|r\$|e-?mail", messages[-1].content, re.I)
    if next_topic == "different_payment":
        messages = turn("Não quero Pix, quero simular à vista no boleto.")
        simulation = json.loads(messages[-2].content)
        assert simulation["simulated"] and simulation["method"] == "boleto"
    else:
        messages = turn("Qual é o horário de atendimento?")
        assert messages[-1].content == answer
    assert model.calls == 2
    state = SessionStore().read("closed-quote")
    assert not any(state[k] for k in ("offers", "agreements", "payments", "deliveries"))


def test_two_sentence_closure_after_a_model_reply_then_acknowledgement(isolated):
    rt = prepared(isolated, "generated-reply")
    opening = "Podemos consultar as condições. O que deseja avaliar?"
    model, turn = conversation(rt, AIMessage(content=opening))
    messages = turn("Você faz negociação?")
    assert messages[-1].content == opening
    previous_length = len(messages)
    for text in ["Não quero outra condição. Pode encerrar a negociação.", "Obrigado"]:
        messages = turn(text)
        assert model.calls == 1
        assert not any(m.type == "tool" for m in messages[previous_length:])
        assert messages[-1].additional_kwargs.get("payment_negotiation_closed")
        assert not re.search(r"\?|outr[ao]|podemos|informe", messages[-1].content, re.I)
    state = SessionStore().read("generated-reply")
    assert not any(state[k] for k in ("offers", "agreements", "payments", "deliveries"))


@pytest.mark.parametrize(
    "reason",
    [
        "A política não permite o desconto solicitado.",
        "Não posso oferecer esse desconto.",
    ],
)
def test_generated_refusal_is_safe_in_stream_and_final_message(
    isolated, monkeypatch, reason
):
    rt = prepared(isolated, "streamed-refusal")
    unwanted = "Caso tenha interesse, posso consultar outras opções de pagamento."
    answer = "O atendimento funciona das nove às dezoito horas."
    model = StreamingModel(messages=iter([say(f"{reason} {unwanted}"), say(answer)]))
    monkeypatch.setattr(llm_fallback, "create_llm", lambda *args: model)
    graph = create_agent(
        model=model,
        tools=[generate_payment_offer],
        middleware=[
            filter_enabled_tools,
            llm_fallback.LLMFallbackMiddleware(),
            payment_confirmation,
            direct_reply,
        ],
        checkpointer=InMemorySaver(),
    )

    def stream_turn(question):
        tokens = []
        final = None
        for mode, event in graph.stream(
            {"messages": [HumanMessage(content=question)]},
            rt.config,
            stream_mode=["messages", "values"],
        ):
            if mode == "messages":
                message, _ = event
                if isinstance(message, AIMessageChunk) and message.content:
                    tokens.append(message.content)
            elif mode == "values":
                final = event["messages"][-1]
        return tokens, final

    tokens, final = stream_turn(
        "A política permite exatamente 25% de desconto? Não quero outra condição por enquanto."
    )
    assert final.content == reason
    assert "".join(tokens) in ("", reason)
    assert final.additional_kwargs["payment_negotiation_closed"]
    _, acknowledged = stream_turn("Ok")
    assert acknowledged.additional_kwargs["payment_negotiation_closed"]
    tokens, final = stream_turn("Qual é o horário de atendimento?")
    assert final.content == answer
    assert len(tokens) > 1 and "".join(tokens) == answer
    assert not final.additional_kwargs.get("payment_negotiation_closed")
    state = SessionStore().read("streamed-refusal")
    assert not any(state[k] for k in ("offers", "agreements", "payments", "deliveries"))


@pytest.mark.parametrize(
    "reply,unauthorized",
    [
        (
            "Podemos fazer 8 parcelas de R$ 156,25.",
            "R$ 156,25",
        ),
        ("Podemos fechar o acordo nessas condições?", "Podemos fechar o acordo"),
        (
            "Para formalizar o acordo, poderia informar seu endereço de e-mail?",
            "informar seu endereço de e-mail",
        ),
    ],
)
@pytest.mark.parametrize("blocked_drafts", [1, 2, 3])
def test_usedigi_model_rephrases_unvalidated_negotiation_before_streaming(
    isolated, monkeypatch, reply, unauthorized, blocked_drafts
):
    key = "usedigi-unguarded-negotiation"
    rt = prepared(isolated, key)
    with SessionStore().transaction(key) as state:
        state.update(
            portfolio_scope_id=2,
            portfolio_tenant_id="usedigi",
            name_context={"provided": True, "source": "form"},
        )
    recovery = "Entendo que um prazo maior ajudaria. Qual prazo funcionaria para você?"
    responses = [say(reply) for _ in range(blocked_drafts)]
    if blocked_drafts < 3:
        responses.append(say(recovery))
    model = StreamingModel(messages=iter(responses))
    monkeypatch.setattr(llm_fallback, "create_llm", lambda *args: model)
    requests = []

    @wrap_model_call
    def record_request(request, handler):
        requests.append(request)
        return handler(request)

    operational_prompt = "Workflow de teste: peça o aceite ao apresentar uma condição."
    graph = create_agent(
        model=model,
        tools=[generate_payment_offer],
        system_prompt=operational_prompt,
        middleware=[
            filter_enabled_tools,
            record_request,
            llm_fallback.LLMFallbackMiddleware(),
            payment_confirmation,
            direct_reply,
        ],
        checkpointer=InMemorySaver(),
    )

    request = HumanMessage(content="Treze prestações caberiam no meu orçamento.")
    chunks = []
    snapshots = []
    expected_outcome = (
        pytest.raises(RuntimeError, match="usedigi_reply_unvalidated")
        if blocked_drafts == 3
        else nullcontext()
    )
    with expected_outcome:
        for mode, event in graph.stream(
            {"messages": [request]},
            rt.config,
            context={"portfolio_context": {"scope_id": 2, "tenant_id": "usedigi"}},
            stream_mode=["messages", "values"],
        ):
            if mode == "messages":
                message, _ = event
                if message.type in {"ai", "AIMessageChunk"} and message.content:
                    chunks.append(message.content)
            elif mode == "values":
                snapshots.append(event["messages"])

    assert unauthorized not in "".join(chunks)
    assert all(
        unauthorized not in message.content
        for messages in snapshots
        for message in messages
        if message.type == "ai"
    )
    if blocked_drafts == 3:
        assert not chunks
        assert all(m.type != "ai" for messages in snapshots for m in messages)
    else:
        assert snapshots[-1][-1].content == recovery
    if blocked_drafts >= 2:
        assert all(
            operational_prompt in r.system_message.content and r.tools
            for r in requests[:2]
        )
        final_request = requests[-1]
        assert (
            "Sua única tarefa é responder à última"
            in final_request.system_message.content
        )
        assert operational_prompt not in final_request.system_message.content
        assert final_request.tools == []
        assert len(final_request.messages) == 1
        assert json.loads(final_request.messages[0].content)["dialogo"] == [
            {"papel": "human", "fala": request.content}
        ]
    assert not SessionStore().read(key).get("pending_payment_quote")
    assert_no_financial_action(key)


def test_usedigi_can_share_an_email_address_for_customer_support(isolated):
    key = "usedigi-verified-support-contact"
    rt = prepared(isolated, key)
    with SessionStore().transaction(key) as state:
        state.update(portfolio_scope_id=2, portfolio_tenant_id="usedigi")
    contact = "Você pode enviar um e-mail para atendimento@example.test."
    _, turn = conversation(
        rt,
        say(contact),
        guard=True,
        context={"portfolio_context": {"scope_id": 2, "tenant_id": "usedigi"}},
    )

    assert turn("Qual é o e-mail do atendimento?")[-1].content == contact
    assert_no_financial_action(key)


def test_usedigi_can_repeat_validated_pending_installment_amount(isolated):
    key = "usedigi-repeat-pending-amount"
    rt = prepared(isolated, key)
    with SessionStore().transaction(key) as state:
        state.update(portfolio_scope_id=2, portfolio_tenant_id="usedigi")
    reply = "As duas primeiras parcelas da proposta ficam em R$ 1.957,81 cada."
    model, turn = conversation(
        rt,
        quote_request(
            "usedigi-preview",
            payment_type="installment",
            method="boleto",
            installments=3,
        ),
        say(reply),
        guard=True,
        context={"portfolio_context": {"scope_id": 2, "tenant_id": "usedigi"}},
    )

    preview = turn("Se possível, gostaria de ter uma ideia de três parcelas no boleto.")
    offer = json.loads(preview[-2].content)["offer"]
    assert offer["installment_schedule"][:2] == ["1957.81", "1957.81"]
    assert turn("Qual é o valor das duas primeiras prestações?")[-1].content == reply
    assert model.calls == 2
    assert_no_financial_action(key)


def test_usedigi_can_quote_without_displaying_unvalidated_tool_call_prose(isolated):
    key = "usedigi-prose-before-tool"
    rt = prepared(isolated, key)
    with SessionStore().transaction(key) as state:
        state.update(portfolio_scope_id=2, portfolio_tenant_id="usedigi")
    response = quote_request(
        "usedigi-preview",
        payment_type="installment",
        method="boleto",
        installments=3,
    )
    response.content = "Para formalizar o acordo, poderia informar seu e-mail?"
    model, turn = conversation(
        rt,
        say("Para formalizar o acordo, poderia informar seu endereço de e-mail?"),
        response,
        guard=True,
        context={"portfolio_context": {"scope_id": 2, "tenant_id": "usedigi"}},
    )

    messages = turn(
        "Se possível, gostaria de ter uma ideia de três parcelas no boleto."
    )
    assert json.loads(messages[-2].content)["simulated"]
    assert messages[-1].additional_kwargs["payment_quote_id"]
    assert all(
        "e-mail" not in message.content for message in messages if message.type == "ai"
    )
    assert model.calls == 2
    assert_no_financial_action(key)
