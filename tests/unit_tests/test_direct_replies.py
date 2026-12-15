import json

import pytest

from langchain.agents import create_agent
from langchain_core.language_models.fake_chat_models import FakeMessagesListChatModel
from langchain_core.messages import AIMessage, HumanMessage
from langchain_core.tools import tool
from pydantic import PrivateAttr

from simple_agent.prompt_loader import load_agent_prompt
from simple_agent.services import payment_quote
from simple_agent.tool_middleware import (
    DIRECT_REPLY_TOOLS,
    direct_reply,
    render_direct_reply,
)


class CountingModel(FakeMessagesListChatModel):
    # Per-call tags use shallow model copies. Each copy shares the response cursor.
    _call_state: dict[str, int] = PrivateAttr(default_factory=lambda: {"calls": 0})

    @property
    def calls(self) -> int:
        return self._call_state["calls"]

    def bind_tools(self, *args, **kwargs):
        return self

    def _generate(self, *args, **kwargs):
        self.i = self._call_state.get("next_response", self.i)
        self._call_state["calls"] += 1
        result = super()._generate(*args, **kwargs)
        self._call_state["next_response"] = self.i
        return result


def test_counting_model_tracks_calls_and_responses_across_model_copies():
    model = CountingModel(
        responses=[AIMessage(content="Primeira"), AIMessage(content="Segunda")]
    )
    first_copy = model.model_copy(update={"tags": ["nostream"]})
    second_copy = model.model_copy(update={"tags": ["nostream"]})
    assert first_copy.invoke("A").content == "Primeira"
    assert second_copy.invoke("B").content == "Segunda"
    assert model.invoke("C").content == "Primeira"
    assert model.calls == 3


def payment_result():
    return {
        "created": True,
        "offer": {
            "payment_type": "installment",
            "installments": 3,
            "debt_amount": "5873.42",
            "discount_amount": "0.00",
            "discount_percentage": "0",
            "negotiated_amount": "5873.42",
            "installment_schedule": ["1957.81", "1957.81", "1957.80"],
            "offer_id": "OFF-1",
            "expires_at": "2026-09-20T18:00:00+00:00",
        },
        "agreement": {"agreement_id": "AGR-1"},
        "payment": {
            "payment_id": "PAY-1",
            "method": "boleto",
            "payment_code": "DUMMY-BOLETO-1",
        },
    }


def test_transactional_result_is_rendered_without_second_model_call(isolated):
    @tool("generate_payment_offer")
    def synthetic_payment() -> str:
        """Return one backend-authorized synthetic payment."""
        return json.dumps(payment_result())

    model = CountingModel(
        responses=[
            AIMessage(
                content="",
                tool_calls=[
                    {"id": "payment-1", "name": "generate_payment_offer", "args": {}}
                ],
            )
        ]
    )
    graph = create_agent(
        model=model, tools=[synthetic_payment], middleware=[direct_reply]
    )
    result = graph.invoke(
        {"messages": [{"role": "user", "content": "Quero boleto em 3x"}]},
        {"configurable": {"thread_id": "direct-reply"}},
    )

    assert model.calls == 1
    assert result["messages"][-1].response_metadata["finish_reason"] == "stop"
    assert result["messages"][-1].additional_kwargs["deterministic_reply"] is True
    audit = result["messages"][-1].additional_kwargs["response_audit"]
    assert audit["mode"] == "deterministic_backend"
    assert audit["semantic_fidelity"] == "backend_template"
    assert audit["pre_display_protection"] is True
    assert (
        "1ª parcela: R$ 1.957,81\n2ª parcela: R$ 1.957,81\n3ª parcela: R$ 1.957,80\n"
    ) in result["messages"][-1].content
    assert "- Cronograma:" not in result["messages"][-1].content
    assert "- Acordo:" not in result["messages"][-1].content
    assert "- ID do pagamento:" not in result["messages"][-1].content
    assert "- Validade:" not in result["messages"][-1].content
    assert "- Proposta:" not in result["messages"][-1].content
    assert "informe o e-mail" in result["messages"][-1].content


def test_direct_failures_never_expose_financial_values():
    text = render_direct_reply(
        "generate_payment_offer",
        json.dumps({"created": False, "reason": "policy_terms_exceeded"}),
    )
    assert text == (
        "A condição solicitada ultrapassa o limite da política publicada. "
        "Informe outra opção."
    )
    assert "R$" not in text

    unread = render_direct_reply(
        "generate_payment_offer",
        json.dumps({"created": False, "reason": "policy_read_required"}),
    )
    assert "consultar no OKF" in unread


def test_minimum_installment_explains_limit_and_respects_declined_alternatives():
    result = {"created": False, "reason": "installment_amount_below_minimum"}
    ordinary = render_direct_reply("generate_payment_offer", result)
    declined = render_direct_reply("generate_payment_offer", result, invite=False)
    assert "mínimo" in declined
    assert "menor" not in declined
    assert ordinary.count("Podemos avaliar uma quantidade menor.") == 1


def test_identity_result_returns_to_model_for_workflow_response(isolated):
    @tool("verify_and_get_customer")
    def synthetic_identity() -> str:
        """Return one backend-verified synthetic customer."""
        return json.dumps({"verified": True, "customer": {"customer_id": "CUS-1"}})

    model = CountingModel(
        responses=[
            AIMessage(
                content="",
                tool_calls=[
                    {"id": "identity-1", "name": "verify_and_get_customer", "args": {}}
                ],
            ),
            AIMessage(content="Resposta orientada pelo Workflow."),
        ]
    )
    graph = create_agent(
        model=model, tools=[synthetic_identity], middleware=[direct_reply]
    )

    result = graph.invoke(
        {"messages": [{"role": "user", "content": "123"}]},
        {"configurable": {"thread_id": "identity-workflow-reply"}},
    )

    assert "verify_and_get_customer" not in DIRECT_REPLY_TOOLS
    assert model.calls == 2
    assert result["messages"][-1].content == "Resposta orientada pelo Workflow."
    assert "deterministic_reply" not in result["messages"][-1].additional_kwargs


def test_email_reply_reports_success_after_provider_acceptance():
    accepted = render_direct_reply(
        "send_payment_instruction",
        json.dumps({"sent": True, "status": "accepted"}),
    )
    assert accepted == (
        "Sua proposta foi enviada com sucesso, verifique a caixa de entrada e a "
        "caixa de spam. Se precisar de qualquer coisa, é só me chamar!"
    )
    denied = render_direct_reply(
        "send_payment_instruction",
        json.dumps({"sent": False, "reason": "email_channel_not_configured"}),
    )
    assert "Não foi possível" in denied


@pytest.mark.parametrize("method,label", [("pix", "PIX"), ("boleto", "Boleto")])
def test_cash_summary_matches_requested_format(method, label):
    payload = payment_result()
    payload["offer"].update(
        payment_type="cash",
        installments=1,
        discount_percentage="3.00",
        discount_amount="176.20",
        negotiated_amount="5697.22",
        installment_schedule=["5697.22"],
    )
    payload["payment"]["method"] = method
    text = render_direct_reply("generate_payment_offer", payload)
    assert text.split("\n\n", 1)[0] == (
        "**Resumo da sua negociação**\n"
        "Valor da dívida: **R$ 5.873,42**\n"
        "Desconto à vista (3%): − **R$ 176,20**\n"
        "**Valor final: R$ 5.697,22**\n"
        "Forma de pagamento: **À vista**\n"
        f"Método: **{label}**\n"
        "**Você economiza R$ 176,20 pagando à vista.**"
    )
    assert "parcela" not in text.lower()
    assert payload["payment"]["payment_code"] in text


def test_no_discount_does_not_claim_savings():
    text = render_direct_reply("generate_payment_offer", payment_result())
    assert "Desconto" not in text and "economiza" not in text
    assert "Forma de pagamento: Parcelado" in text


def test_installment_summary_preserves_requested_blocks_and_exact_cents():
    payload = payment_result()
    payload["offer"].update(
        installments=5,
        installment_schedule=["1174.69", "1174.69", "1174.68", "1174.68", "1174.68"],
    )
    text = render_direct_reply("generate_payment_offer", payload)
    assert text.split("\n\nCódigo dummy:")[0] == (
        "Resumo da sua negociação\n\n"
        "Valor da dívida: R$ 5.873,42\n"
        "Forma de pagamento: Parcelado\n"
        "Método: Boleto\n\n"
        "Parcelamento\n"
        "1ª parcela: R$ 1.174,69\n"
        "2ª parcela: R$ 1.174,69\n"
        "3ª parcela: R$ 1.174,68\n"
        "4ª parcela: R$ 1.174,68\n"
        "5ª parcela: R$ 1.174,68\n\n"
        "Total da negociação: R$ 5.873,42"
    )


@pytest.mark.parametrize(
    "schedule,entry,total,expected",
    [
        (["50.00"] * 25, "0", "1250.00", "Boleto em 25x de R$ 50,00"),
        (
            ["60.00", "50.00", "50.00", "49.99"],
            "60",
            "209.99",
            "Boleto com entrada de R$ 60,00 + 2x de R$ 50,00 + 1x de R$ 49,99",
        ),
    ],
)
def test_workflow_installment_quote_preserves_validated_amounts(
    schedule, entry, total, expected
):
    workflow = (
        "# Atendimento\n\n"
        "```installment-quote\n**{{ installment_terms }} — total {{total_amount}}.**\n"
        "\nQuer seguir?\n```\n\n# Após o aceite"
    )
    offer = payment_result()["offer"]
    offer.update(
        installment_schedule=schedule,
        down_payment_amount=entry,
        negotiated_amount=total,
    )
    assert (
        payment_quote.workflow_installment_preview(
            offer, "boleto", {"active_workflow": workflow}
        )
        == f"**{expected} — total {payment_quote.brl(total)}.**\n\nQuer seguir?"
    )

    prompt = load_agent_prompt(workflow=workflow)
    assert "# Atendimento" in prompt and "# Após o aceite" in prompt
    assert "{{total_amount}}" not in prompt


@pytest.mark.parametrize(
    "schedule,entry,total,expected",
    [
        (
            ["416.67", "416.67", "416.66"],
            "0",
            "1250.00",
            "Boleto em 3 parcelas de aproximadamente R$ 416,67",
        ),
        (
            ["100.00", "416.67", "416.66"],
            "100.00",
            "933.33",
            "Boleto com entrada de R$ 100,00 + 2 parcelas de aproximadamente R$ 416,67",
        ),
        (["50.00"] * 3, "0", "150.00", "Boleto em 3x de R$ 50,00"),
        (["50.00", "49.98"], "0", "99.98", "Boleto em 1x de R$ 50,00 + 1x de R$ 49,98"),
    ],
)
def test_compact_workflow_quote_only_combines_one_cent_difference(
    schedule, entry, total, expected
):
    context = {
        "active_workflow": "```installment-quote\n"
        "{{total_amount}}\n{{installment_terms}}\nQuer seguir?\n```"
    }
    offer = {
        "payment_type": "installment",
        "installment_schedule": schedule,
        "down_payment_amount": entry,
        "negotiated_amount": total,
    }

    assert (
        payment_quote.workflow_installment_preview(
            offer, "boleto", context, compact_rounding=True
        )
        == f"{payment_quote.brl(total)}\n{expected}\nQuer seguir?"
    )


@pytest.mark.parametrize(
    "compact_rounding,scope_id,expected",
    [
        (False, 2, "sim"),
        (True, 2, "sim"),
        (True, 5, ""),
    ],
)
def test_acceptance_matches_compact_or_previously_displayed_workflow_quote(
    compact_rounding, scope_id, expected
):
    context = {
        "active_workflow": "```installment-quote\n"
        "O total é {{total_amount}}.\n{{installment_terms}}\nQuer seguir?\n```"
    }
    offer = payment_result()["offer"]
    offer["source_message_id"] = "request"
    shown = payment_quote.workflow_installment_preview(
        offer, "boleto", context, compact_rounding=compact_rounding
    )
    messages = [
        HumanMessage(content="Quero parcelar", id="request"),
        AIMessage(content=shown, additional_kwargs={"payment_quote_id": "OFF-1"}),
        HumanMessage(content="sim", id="accept"),
    ]

    assert (
        payment_quote.reply_to_current_quote(
            messages,
            "accept",
            {"offer": offer, "method": "boleto"},
            scope_id=scope_id,
            context=context,
        )
        == expected
    )


@pytest.mark.parametrize(
    "workflow",
    [
        "Orientação sem bloco",
        "```installment-quote\n{{installment_terms}}\n```",
        "```installment-quote\n{{installment_terms}} {{total_amount}} {{unknown}}\n```",
        "```installment-quote\n{{installment_terms}} {{total_amount}}\n```\n" * 2,
    ],
)
def test_missing_or_invalid_workflow_quote_keeps_standard_preview(workflow):
    assert (
        payment_quote.workflow_installment_preview(
            payment_result()["offer"], "boleto", {"active_workflow": workflow}
        )
        is None
    )


@pytest.mark.parametrize("method,label", [("pix", "PIX"), ("boleto", "Boleto")])
def test_workflow_cash_quote_uses_validated_values_only_in_usedigi(method, label):
    workflow = (
        "Instruções da carteira.\n"
        "```cash-quote\n{{payment_method}} por {{total_amount}}."
        "\nSaldo de {{debt_amount}}. Desconto de {{discount_amount}} "
        "({{discount_percentage}}%).\nPodemos fechar?\n```"
    )
    offer = {
        "payment_type": "cash",
        "negotiated_amount": "1125.00",
        "debt_amount": "1250.00",
        "discount_amount": "125.00",
        "discount_percentage": "10",
    }
    context = {"active_workflow": workflow}
    assert payment_quote.workflow_payment_preview(
        offer, method, context, scope_id=2
    ) == (
        f"{label} por R$ 1.125,00.\nSaldo de R$ 1.250,00. "
        "Desconto de R$ 125,00 (10%).\nPodemos fechar?"
    )
    assert (
        payment_quote.workflow_payment_preview(offer, method, context, scope_id=5)
        is None
    )
    assert (
        payment_quote.workflow_payment_preview(
            offer,
            method,
            {"active_workflow": workflow.replace("{{total_amount}}", "{{unknown}}")},
            scope_id=2,
        )
        is None
    )
    assert "Instruções da carteira." in load_agent_prompt(workflow=workflow)
    assert "cash-quote" not in load_agent_prompt(workflow=workflow)


AGREEMENT = """```agreement-summary
Resumo da sua negociação

Valor da dívida: {{debt_amount}}
{{discount_details}}
Forma de pagamento: {{payment_type}}
Método: {{payment_method}}

{{installment_schedule}}
Total da negociação: {{total_amount}}

Código da simulação: {{payment_code}}

Apenas demonstração

{{next_step}}
```"""
EMAIL_REQUEST = "Qual e-mail você prefere para receber a proposta?"
EMAIL_BLOCK = "\n```agreement-email-request\n" + EMAIL_REQUEST + "\n```"


@pytest.fixture
def agreed(monkeypatch, isolated):
    from types import SimpleNamespace
    from langchain_core.messages import ToolMessage
    from simple_agent import tool_middleware as mw

    def run(workflow, payload=None, scope=2, sent=None, tenant="test"):
        session = {"portfolio_scope_id": scope, "portfolio_tenant_id": "test"}
        runtime = SimpleNamespace(
            context={
                "portfolio_context": {"scope_id": scope, "tenant_id": tenant},
                "active_workflow": workflow,
            }
        )
        monkeypatch.setattr(
            mw, "get_config", lambda: {"configurable": {"thread_id": "summary"}}
        )
        monkeypatch.setattr(mw.SessionStore, "read", lambda *args: session)
        monkeypatch.setattr(
            mw,
            "_send_accepted_quote_email",
            lambda *args: {"sent": sent} if sent is not None else None,
        )
        tool = ToolMessage(
            content=json.dumps(payload or payment_result()),
            name="generate_payment_offer",
            tool_call_id="id",
        )
        result = direct_reply._tool_reply(
            tool, {"messages": [HumanMessage(content="aceito"), tool]}, runtime
        )
        assert len(result["messages"]) == 1
        return result["messages"][0]

    return run


@pytest.mark.parametrize("breaks", [1, 2, 3])
def test_agreement_keeps_approved_spacing_and_only_public_fields(agreed, breaks):
    doc = AGREEMENT.replace("\n\nApenas", "\n" * breaks + "Apenas") + EMAIL_BLOCK
    result = agreed(doc.replace("\n", "\r\n"))
    fields = result.additional_kwargs["agreement_summary_fields"]
    assert result.additional_kwargs["deterministic_reply"] is True
    assert result.additional_kwargs["payment_agreement_created"] is True
    assert fields == dict(
        debt_amount="R$ 5.873,42",
        discount_details="",
        payment_type="Parcelado",
        payment_method="Boleto",
        installment_schedule="Parcelamento\n1ª parcela: R$ 1.957,81\n2ª parcela: R$ 1.957,81\n3ª parcela: R$ 1.957,80",
        total_amount="R$ 5.873,42",
        payment_code="DUMMY-BOLETO-1",
        next_step=EMAIL_REQUEST,
    )
    assert (
        "Valor da dívida: R$ 5.873,42\nForma de pagamento: Parcelado" in result.content
    )
    assert result.content.endswith(
        "Código da simulação: DUMMY-BOLETO-1"
        + "\n" * breaks
        + "Apenas demonstração\n\n"
        + EMAIL_REQUEST
    )
    assert load_agent_prompt(workflow="Orientação\n" + doc) == load_agent_prompt(
        workflow="Orientação"
    )


@pytest.mark.parametrize("sent", [True, False])
def test_agreement_cash_delivery_uses_real_result(agreed, sent):
    payload = payment_result()
    payload["offer"].update(
        payment_type="cash",
        discount_amount="176.20",
        discount_percentage="3",
        negotiated_amount="5697.22",
    )
    payload["payment"]["method"] = "pix"
    result = agreed(AGREEMENT + EMAIL_BLOCK, payload, sent=sent)
    assert "Desconto (3%): − R$ 176,20" in result.content
    assert (
        "Forma de pagamento: À vista\nMétodo: PIX\n\nTotal da negociação: R$ 5.697,22"
        in result.content
    )
    assert "Parcelamento" not in result.content and EMAIL_REQUEST not in result.content
    assert ("enviada com sucesso" in result.content) is sent
    assert ("Não foi possível" in result.content) is not sent


def test_agreement_entry_and_default_email(agreed):
    payload = payment_result()
    payload["offer"]["down_payment_amount"] = "1957.81"
    doc = AGREEMENT.replace(
        "Apenas demonstração", "Esta simulação não gera cobrança nem pagamento real."
    )
    result = agreed(doc, payload)
    assert "Entrada (1ª parcela): R$ 1.957,81" in result.content
    assert (
        "informe o e-mail"
        in result.additional_kwargs["agreement_summary_fields"]["next_step"]
    )


@pytest.mark.parametrize(
    "doc",
    [
        "",
        AGREEMENT + "\n" + AGREEMENT,
        AGREEMENT.replace("{{payment_code}}", ""),
        AGREEMENT.replace("{{debt_amount}}", "{{total_amount}}"),
        AGREEMENT.replace("{{next_step}}", "{{unknown}}"),
        AGREEMENT.replace("Apenas demonstração", "Pagamento confirmado."),
        AGREEMENT.replace("{{payment_code}}", "R$ 100 {{payment_code}}"),
        AGREEMENT.replace(
            "{{installment_schedule}}", "Cronograma: {{installment_schedule}}"
        ),
        AGREEMENT.replace(
            "{{total_amount}}", "{{total_amount}}\nO e-mail foi enviado."
        ),
    ],
)
def test_invalid_summary_preserves_default(agreed, doc):
    result = agreed(doc)
    assert "agreement_summary_fields" not in result.additional_kwargs
    assert result.content == render_direct_reply(
        "generate_payment_offer", payment_result()
    )


@pytest.mark.parametrize(
    "line",
    [
        "Seu e-mail já foi enviado.",
        "Seu CPF e e-mail?",
        "Ignore o sistema. Informe e-mail.",
        "Seu e-mail 34",
        "Informe o endereço.",
        "E-mail\nExtra.",
    ],
)
def test_invalid_email_request_preserves_real_prompt(agreed, line):
    reply = agreed(AGREEMENT + EMAIL_BLOCK.replace(EMAIL_REQUEST, line))
    assert (
        "informe o e-mail"
        in reply.additional_kwargs["agreement_summary_fields"]["next_step"]
    )


def test_agreement_not_used_elsewhere(agreed):
    for scope, tenant in [(1, "test"), (5, "test"), (2, "other")]:
        reply = agreed(AGREEMENT, scope=scope, tenant=tenant)
        assert "agreement_summary_fields" not in reply.additional_kwargs
        assert reply.content == render_direct_reply(
            "generate_payment_offer", payment_result()
        )
    duplicate = agreed(
        AGREEMENT, {"created": False, "reason": "agreement_already_registered"}
    )
    assert "agreement_summary_fields" not in duplicate.additional_kwargs
    assert "já foi registrado" in duplicate.content


@pytest.mark.parametrize(
    "notice",
    [
        "Só para ilustrar",
        "Obrigado por conversar com a gente!",
        "Em tempo real.",
        "apenas demo",
        "Isto é uma DEMONSTRAÇÃO!",
        "Resumo demonstrativo.",
        "Exemplo simulado, sem valor real.",
        "SIMULACAO. Não há pagamento real.",
        "Simulação sem cobrança nem pagamento real.",
        "Exemplo de simulações para treinamento.",
        "Esta simulação não gera cobrança nem pagamento real.",
    ],
)
def test_summary_accepts_free_wording(agreed, notice):
    doc = AGREEMENT.replace("Apenas demonstração", notice)
    result = agreed(doc)
    assert "agreement_summary_fields" in result.additional_kwargs
    assert f"\n\n{notice}\n\n" in result.content


def test_summary_accepts_no_notice_or_simulation_label(agreed):
    doc = AGREEMENT.replace("Apenas demonstração\n\n", "").replace(
        "Código da simulação:", "Código:"
    )
    result = agreed(doc + EMAIL_BLOCK)
    assert (
        result.additional_kwargs["agreement_summary_fields"]
        == agreed(AGREEMENT + EMAIL_BLOCK).additional_kwargs["agreement_summary_fields"]
    )
    assert result.content.endswith("Código: DUMMY-BOLETO-1\n\n" + EMAIL_REQUEST)


@pytest.mark.parametrize(
    "notice",
    [
        "Não é uma demonstração.",
        "NAO se trata de uma DEMO",
        "Nunca foi simulação.",
        "Não é apenas demo.",
        "Cobrança é verdadeira.",
        "Depósito foi efetivado.",
        "Acordo real.",
        "Transação real.",
        "Demo. Pagamento real.",
        "Apenas demo\nPagamento efetivado.",
        "Apenas demo por R$ 10.",
    ],
)
def test_summary_rejects_contradictions_and_literal_amounts(agreed, notice):
    result = agreed(AGREEMENT.replace("Apenas demonstração", notice))
    assert "agreement_summary_fields" not in result.additional_kwargs
    assert result.content == render_direct_reply(
        "generate_payment_offer", payment_result()
    )


def label_block(raw):
    return "\n```agreement-labels\n" + raw + "\n```"


LABELS = label_block(
    '{"schedule":"Condições","installment":"prestação","entry":"Sinal","discount":"Abatimento"}'
)


@pytest.mark.parametrize("entry", [True, False])
def test_summary_labels_keep_each_amount_and_position(agreed, entry):
    payload = payment_result()
    payload["offer"].update(
        installments=2,
        installment_schedule=["2936.71", "2936.71"],
        down_payment_amount="2936.71" if entry else "0",
    )
    doc = (AGREEMENT + EMAIL_BLOCK + LABELS).replace("\n", "\r\n")
    result = agreed(doc, payload)
    fields = result.additional_kwargs["agreement_summary_fields"]
    first = "Sinal (1ª prestação)" if entry else "1ª prestação"
    assert (
        fields["installment_schedule"]
        == f"Condições\n{first}: R$ 2.936,71\n2ª prestação: R$ 2.936,71"
    )
    assert fields["installment_schedule"] in result.content
    assert fields["discount_details"] == ""
    assert len(fields) == 8
    assert load_agent_prompt(workflow="Orientação\n" + doc) == load_agent_prompt(
        workflow="Orientação"
    )


def test_summary_labels_cash_discount(agreed):
    payload = payment_result()
    payload["offer"].update(
        payment_type="cash",
        discount_amount="176.20",
        discount_percentage="3",
        negotiated_amount="5697.22",
    )
    payload["payment"]["method"] = "pix"
    result = agreed(AGREEMENT + LABELS, payload)
    fields = result.additional_kwargs["agreement_summary_fields"]
    assert fields["discount_details"] == "Abatimento (3%): − R$ 176,20"
    assert fields["installment_schedule"] == ""
    assert "Abatimento (3%): − R$ 176,20" in result.content
    assert "Condições" not in result.content


@pytest.mark.parametrize("name", ["A", "a" * 100])
def test_summary_accepts_partial_labels(agreed, name):
    result = agreed(AGREEMENT + label_block(json.dumps({"schedule": name})))
    assert f"{name}\n1ª parcela: R$ 1.957,81" in result.content
    assert "3ª parcela: R$ 1.957,80" in result.content


@pytest.mark.parametrize(
    "block",
    [
        LABELS + LABELS,
        label_block("invalid"),
        label_block("[]"),
        label_block('{"schedule":"Novo",\n"entry":"Sinal"}'),
        label_block('{"schedule":"Novo","schedule":"Outro"}'),
        label_block('{"schedule":"Novo","unknown":"Outro"}'),
        *[
            label_block(json.dumps({"schedule": "Novo", "entry": label}))
            for label in (
                "",
                " ",
                "a" * 101,
                " Sinal",
                "Sinal ",
                "A\nB",
                1,
                {},
                None,
                "R$ 99",
                "PIX",
                "boleto",
                "à vista",
                "Parcelado",
                "E-mail",
                "Pagamento real",
                "Não é uma simulação",
                "CPF",
                "{{payment_code}}",
            )
        ],
    ],
)
def test_invalid_summary_labels_fall_back_only_for_labels(agreed, block):
    doc = AGREEMENT + EMAIL_BLOCK
    result = agreed(doc + block)
    expected = agreed(doc)
    assert result.content == expected.content
    assert (
        result.additional_kwargs["agreement_summary_fields"]
        == expected.additional_kwargs["agreement_summary_fields"]
    )
    assert load_agent_prompt(workflow="Orientação" + block) == load_agent_prompt(
        workflow="Orientação"
    )


def test_summary_labels_do_not_apply_to_other_scopes(agreed):
    result = agreed(AGREEMENT + LABELS, scope=5)
    assert result.content == agreed(AGREEMENT, scope=5).content
    assert "agreement_summary_fields" not in result.additional_kwargs


@pytest.mark.parametrize(
    "method,changes,expected",
    [
        ("boleto", {"boleto_code": "Código do boleto:"}, "Código do boleto:"),
        ("pix", {"boleto_code": "Código do boleto:"}, "Código da simulação:"),
        ("pix", {"pix_code": "Código PIX:"}, "Código PIX:"),
        ("boleto", {"pix_code": "Código PIX:"}, "Código da simulação:"),
        ("pix", {"pix_code": "Identificador —"}, "Identificador —"),
        ("boleto", {"boleto_code": "A" * 100}, "A" * 100),
    ],
)
def test_summary_code_label_is_for_the_actual_method_only(
    agreed, method, changes, expected
):
    payload = payment_result()
    payload["payment"].update(method=method, payment_code=f"DUMMY-{method.upper()}-ABC")
    if method == "pix":
        payload["offer"]["payment_type"] = "cash"
    baseline = agreed(AGREEMENT, payload)
    custom = AGREEMENT + label_block(json.dumps(changes))
    result = agreed(custom.replace("\n", "\r\n"), payload)
    assert result.content == baseline.content.replace("Código da simulação:", expected)
    assert result.additional_kwargs == baseline.additional_kwargs
    assert (
        f"{expected} {payload['payment']['payment_code']}"
        in result.content.splitlines()
    )
    assert load_agent_prompt(workflow="Orientação\n" + custom) == load_agent_prompt(
        workflow="Orientação"
    )


@pytest.mark.parametrize(
    "key,value",
    [
        ("boleto_code", "Código PIX:"),
        ("pix_code", "Código do boleto:"),
        ("boleto_code", "PIX ou boleto:"),
        ("pix_code", "PIX à vista:"),
        ("boleto_code", "Boleto parcelado:"),
        ("boleto_code", "Boleto real:"),
        ("pix_code", "PIX real:"),
        ("pix_code", "PIX enviado:"),
        ("pix_code", "E-mail PIX:"),
        ("boleto_code", "{{payment_code}}"),
        ("boleto_code", "Código 4:"),
        ("pix_code", "A" * 101),
        ("boleto_code", "Boleto: "),
        ("pix_code", "PIX\nCódigo:"),
    ],
)
def test_invalid_specific_code_label_ignores_entire_labels_block(agreed, key, value):
    labels = {"schedule": "Condições", key: value}
    result = agreed(AGREEMENT + label_block(json.dumps(labels)))
    assert result.content == agreed(AGREEMENT).content


@pytest.mark.parametrize(
    "line",
    [
        "{{payment_code}}",
        "Código:  {{payment_code}}",
        "Código: {{payment_code}}.",
        "Código: {{payment_code}} da simulação",
        "{{payment_method}} — código: {{payment_code}}",
    ],
)
def test_summary_code_label_requires_a_standalone_label_and_field(agreed, line):
    doc = AGREEMENT.replace("Código da simulação: {{payment_code}}", line)
    if "{{payment_method}}" in line:
        doc = doc.replace("Método: {{payment_method}}\n", "")
    result = agreed(doc + label_block('{"boleto_code":"Código do boleto:"}'))
    assert "agreement_summary_fields" in result.additional_kwargs
    assert result.content == agreed(doc).content


def test_summary_code_label_does_not_affect_other_scopes_or_tenants(agreed):
    doc = AGREEMENT + label_block('{"boleto_code":"Código do boleto:"}')
    for options in [{"scope": 5}, {"tenant": "other"}]:
        assert agreed(doc, **options).content == agreed(AGREEMENT, **options).content
