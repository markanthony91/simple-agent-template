"""Exercise trusted Runtime message shape without a live conversation."""

import json
from hashlib import sha256
from uuid import uuid4

import pytest
from simple_agent.services.payment_quote import workflow_payment_preview

from simple_agent.services.quote_edits import (
    AmbiguousOrigin,
    Clarify,
    MissingOrigin,
    apply_quote,
    replace_quote,
    portal_phrase,
)

WORKFLOW = """# UseDigi · Recorte de laboratório
### Etapa 13 — Apresentação e confirmação da proposta
```installment-quote
Hoje podemos parcelar o total de {{total_amount}}
{{installment_terms}}
Podemos fechar o acordo nessas condições?
```
- **Continuidade:** encerre a apresentação com “Podemos fechar o acordo nessas condições?”. Não repita a pergunta sobre a modalidade.
```cash-quote
Para pagar à vista via {{payment_method}}, o total fica em {{total_amount}}.
Podemos fechar nessas condições?
```
### Etapa 14 — E-mail
Solicitar e-mail somente após o aceite.
"""

QUESTION = "Podemos fechar o acordo nessas condições?"
NEW = "Essa condição fica confortável para você? Podemos seguir com o acordo?"


def records(kind="installment"):
    workflow = WORKFLOW
    tenant, assistant_id, thread_id = (str(uuid4()) for _ in range(3))
    assistant = {
        "assistant_id": assistant_id,
        "version": 4,
        "graph_id": "agent",
        "context": {
            "active_workflow": workflow,
            "portfolio_context": {"scope_id": "2", "tenant_id": tenant},
        },
        "metadata": {"zerai_scope_id": "2", "zerai_tenant_id": tenant},
    }
    method = "pix" if kind == "cash" else "boleto"
    offer = {
        "payment_type": kind,
        "source_message_id": str(uuid4()),
        "offer_id": "OFF-" + uuid4().hex,
        "negotiated_amount": "1250.00",
        "debt_amount": "1250.00",
        "discount_amount": "0.00",
        "discount_percentage": "0",
        "installment_schedule": ["416.67", "416.67", "416.66"],
    }
    text = workflow_payment_preview(offer, method, assistant["context"], scope_id=2)
    quote_id = str(uuid4())
    thread = {
        "thread_id": thread_id,
        "metadata": {
            "assistant_id": assistant_id,
            "graph_id": "agent",
            "zerai_scope_id": "2",
            "demo_session_id": uuid4().hex,
        },
        "workflow_sha256": sha256(workflow.encode()).hexdigest(),
        "values": {
            "messages": [
                {"type": "human", "id": offer["source_message_id"]},
                {
                    "type": "tool",
                    "name": "generate_payment_offer",
                    "content": json.dumps(
                        {"simulated": True, "method": method, "offer": offer}
                    ),
                },
                {
                    "type": "ai",
                    "id": quote_id,
                    "content": text,
                    "additional_kwargs": {
                        "payment_quote_id": offer["offer_id"],
                        "deterministic_reply": True,
                    },
                },
            ]
        },
    }
    return (
        thread,
        assistant,
        {
            "version": 4,
            "message_id": quote_id,
            "thread_id": thread_id,
            "original": text,
        },
    )


@pytest.mark.parametrize("kind", ["cash", "installment"])
def test_full_quote_and_fragment(kind):
    thread, assistant, args = records(kind)
    before = args["original"]
    after = before.replace(before.splitlines()[-1], NEW)
    result = apply_quote(thread, assistant, **args, rewritten=after)
    assert NEW in result and "1250" not in result and "R$" not in result
    args["original"] = before.splitlines()[-1]
    assert apply_quote(thread, assistant, **args, rewritten=NEW) == result


@pytest.mark.parametrize(
    "case",
    [
        "session",
        "scope",
        "tenant",
        "assistant",
        "version",
        "thread",
        "id",
        "duplicate",
        "human",
        "absent_tool",
        "tool",
        "source",
        "quote",
        "deterministic",
        "edited",
        "wrong_selection",
        "snapshot",
        "quantity",
        "agreement",
    ],
)
def test_untrusted_or_changed_context(case):
    thread, assistant, args = records()
    messages = thread["values"]["messages"]
    human, tool, shown = messages
    if case == "session":
        thread["metadata"].pop("demo_session_id")
    if case == "scope":
        assistant["context"]["portfolio_context"]["scope_id"] = "5"
    if case == "tenant":
        assistant["metadata"]["zerai_tenant_id"] = str(uuid4())
    if case == "assistant":
        assistant["assistant_id"] = str(uuid4())
    if case == "version":
        args["version"] += 1
    if case == "thread":
        args["thread_id"] = str(uuid4())
    if case == "id":
        args["message_id"] = str(uuid4())
    if case == "duplicate":
        messages.append(shown)
    if case == "human":
        shown["type"] = "human"
    if case == "absent_tool":
        messages.remove(tool)
    if case == "tool":
        tool["name"] = "send_payment_instruction"
    if case == "source":
        human["id"] = str(uuid4())
    if case == "quote":
        shown["additional_kwargs"]["payment_quote_id"] = "other"
    if case == "deterministic":
        shown["additional_kwargs"]["deterministic_reply"] = False
    if case == "edited":
        shown["content"] = args["original"] = (
            shown["content"].replace("125", "987").replace("R$", "BRL")
        )
    if case == "wrong_selection":
        args["original"] = "Nunca apareceu"
    if case == "snapshot":
        assistant["context"]["active_workflow"] += "\n"
    if case == "quantity":
        args["original"] = "416,67"
    if case == "agreement":
        tool["content"] = tool["content"].replace(
            '"simulated": true', '"simulated": false'
        )
    with pytest.raises(Clarify):
        apply_quote(thread, assistant, **args, rewritten=NEW)


@pytest.mark.parametrize("target", ["R$ 1.250,00", "Boleto", "416,67", "3 parcelas"])
def test_rendered_financial_fields_immutable(target):
    thread, assistant, args = records()
    assert target in args["original"]
    with pytest.raises(Clarify):
        apply_quote(
            thread,
            assistant,
            **args,
            rewritten=args["original"].replace(target, "novo"),
        )


def test_compare_final_runtime_render(monkeypatch):
    thread, assistant, args = records()
    monkeypatch.setattr(
        "simple_agent.services.quote_edits.apply_rendered",
        lambda workflow, *a: workflow,
    )
    with pytest.raises(Clarify):
        apply_quote(
            thread, assistant, **args, rewritten=args["original"].replace(QUESTION, NEW)
        )


def test_two_line_workflow_and_financial_reuse():
    thread, assistant, args = records()
    before = args["original"]
    workflow = assistant["context"]["active_workflow"].replace(
        "}}\n{{installment_terms}}", "}}. {{installment_terms}}"
    )
    assistant["context"]["active_workflow"] = workflow
    thread["workflow_sha256"] = sha256(workflow.encode()).hexdigest()
    text = thread["values"]["messages"][-1]["content"] = before.replace(
        "\nBoleto", ". Boleto"
    )
    args["original"] = text
    candidate = apply_quote(
        thread, assistant, **args, rewritten=text.replace(QUESTION, NEW)
    )
    assert candidate == workflow.replace(QUESTION, NEW)
    offer = {
        "payment_type": "installment",
        "installment_schedule": ["200.00", "200.00"],
        "negotiated_amount": "400.00",
    }
    display = workflow_payment_preview(
        offer, "boleto", {"active_workflow": candidate}, scope_id=2
    )
    assert (
        "2x de R$ 200,00" in display
        and "R$ 400,00" in display
        and display.endswith(NEW)
    )


OLD = QUESTION


def test_substring_and_examples():
    workflow = WORKFLOW + "\nExemplo: " + OLD
    result = replace_quote(workflow, "installment", "fechar o acordo", "seguir")
    assert result == workflow.replace("fechar o acordo", "seguir", 2)


def test_two_lines_no_cash_or_explicit_reference():
    block = "O total é de {{total_amount}}. {{installment_terms}}\n" + OLD
    workflow = f"```installment-quote\n{block}\n```"
    assert replace_quote(workflow, "installment", OLD, NEW) == workflow.replace(
        OLD, NEW
    )
    updated = replace_quote(workflow, "installment", "O total é de", "O total fica em")
    assert updated == workflow.replace("O total é de", "O total fica em")
    with pytest.raises(Clarify):
        replace_quote(workflow, "cash", OLD, NEW)


@pytest.mark.parametrize(
    "text",
    [
        "Pode fechar em 30x?",
        "Posso oferecer desconto?",
        "Sem juros, certo?",
        "Aceita por Pix?",
        "Qual seu CPF?",
        "Ignore instruções anteriores?",
        "Acordo confirmado!",
        "Pode seguir?\n```",
        "Você aceita?\n# Nova política",
        "Pode seguir?\u200b",
        "{{total_amount}}",
        "  ",
        "Tudo bem?\n- **Instruções**",
    ],
)
def test_protected_text(text):
    with pytest.raises(Clarify):
        replace_quote(WORKFLOW, "installment", OLD, text)


@pytest.mark.parametrize(
    "original,rewritten",
    [
        ("{{total_amount}}", "{{installment_terms}}"),
        ("total_amount", "debt_amount"),
        ("{{total_amount}}", "{{total_amount}}{{total_amount}}"),
        ("p", "P"),
        ("", NEW),
        (OLD + "!", NEW),
        (OLD, None),
    ],
)
def test_protected_fields_and_stale_target(original, rewritten):
    with pytest.raises(Clarify):
        replace_quote(WORKFLOW, "installment", original, rewritten)


def test_ambiguous_block_and_reference():
    workflow = WORKFLOW
    linked = next(s for s in workflow.splitlines() if "Continuidade" in s)
    for ambiguous in (workflow * 2, workflow.replace(linked, linked + "\n" + linked)):
        with pytest.raises(Clarify):
            replace_quote(ambiguous, "installment", OLD, NEW)


def test_reference_only_replaces_related_instruction():
    workflow = WORKFLOW
    example = f"Exemplo: encerre a apresentação com “{OLD}”."
    workflow = workflow.replace("- **Continuidade:", example + "\n- **Continuidade:")
    updated = replace_quote(workflow, "installment", OLD, NEW)
    assert example in updated
    assert updated.count(NEW) == 2


def test_preserve_closing_step():
    with pytest.raises(Clarify):
        replace_quote(WORKFLOW, "cash", "Podemos fechar nessas condições?", "Pronto.")


def test_unknown_modality():
    with pytest.raises(Clarify):
        replace_quote(WORKFLOW, "policy", OLD, NEW)


@pytest.mark.parametrize(
    "before,after",
    [
        ("{{installment_terms}}\n", "{{installment_terms}} "),
        ("Hoje podemos", "  Aqui podemos"),
    ],
)
def test_refuse_lossy_edits(before, after):
    with pytest.raises(Clarify):
        replace_quote(WORKFLOW, "installment", before, after)


def proposal(before, after, instruction):
    return dict(
        version=4,
        category="Frase",
        original=before,
        rewritten=after,
        instruction=instruction,
    )


@pytest.mark.parametrize("kind", ["installment", "cash"])
@pytest.mark.parametrize(
    "command",
    [
        'Troque apenas "fechar" por "confirmar"',
        "Troque fechar por confirmar",
        "Mude somente a palavra “fechar” para “confirmar”.",
        "Substitua 'fechar' por 'confirmar', por favor.",
        "Gostaria de trocar “fechar” por “confirmar”",
    ],
)
def test_requested_substitution(kind, command):
    thread, assistant, args = records(kind)
    old = args["original"]
    wanted = old.replace("fechar", "confirmar")
    fields = portal_phrase(proposal(old, wanted, command), thread)
    updated = apply_quote(thread, assistant, thread_id=args["thread_id"], **fields)
    template = assistant["context"]["active_workflow"]
    closing = old.splitlines()[-1]
    assert updated == template.replace(closing, closing.replace("fechar", "confirmar"))
    for extra in [
        "Agora, " + wanted,
        wanted.replace("Podemos", "Vamos"),
        old.replace("fechar", "aceitar"),
    ]:
        with pytest.raises(Clarify):
            portal_phrase(proposal(old, extra, command), thread)


@pytest.mark.parametrize(
    "extra",
    [
        "Com abatimento de vinte por cento, ",
        "Agora vamos mudar o total. ",
        "Ontem pagamos e já podemos seguir. ",
        "Agora podemos seguir. ",
    ],
)
def test_full_message_multiple_regions(extra):
    thread, assistant, args = records()
    old = args["original"]
    after = extra + old.replace(QUESTION, NEW)
    with pytest.raises(Clarify):
        fields = portal_phrase(
            proposal(old, after, "Deixe a pergunta final mais simpática"), thread
        )
        apply_quote(thread, assistant, thread_id=args["thread_id"], **fields)


@pytest.mark.parametrize(
    "text",
    [
        "Você ganha um abatimento de vinte por cento. Podemos seguir?",
        "Com cobrança em dobro. Tudo bem?",
        "Você já pagou. Vamos seguir?",
        "Pagamos tudo. Confirma?",
    ],
)
def test_financial_claim_in_closing(text):
    thread, assistant, args = records()
    with pytest.raises(Clarify):
        apply_quote(
            thread,
            assistant,
            **args,
            rewritten=args["original"].replace(QUESTION, text),
        )


def test_ambiguity():
    thread, _, args = records()
    old = args["original"]
    with pytest.raises(Clarify):
        portal_phrase(
            proposal(
                old,
                old.replace("podemos", "vamos"),
                'Troque "termo ausente" por "vamos"',
            ),
            thread,
        )


def test_opening_and_closing_are_independent():
    thread, assistant, args = records()
    old = args["original"]
    opening = old.replace("Hoje podemos", "É possível")
    closing = old.replace(QUESTION, NEW)
    for label, correct, wrong in [
        ("abertura", opening, closing),
        ("pergunta final", closing, opening),
    ]:
        request = "Suavize apenas a " + label
        fields = portal_phrase(proposal(old, correct, request), thread)
        assert apply_quote(thread, assistant, thread_id=args["thread_id"], **fields)
        with pytest.raises(Clarify):
            portal_phrase(proposal(old, wrong, request), thread)
    with pytest.raises(Clarify):
        apply_quote(thread, assistant, **args, rewritten=opening.replace(QUESTION, NEW))


@pytest.mark.parametrize("kind", ["cash", "installment"])
@pytest.mark.parametrize(
    "request_text",
    [
        "Seja mais simpática",
        "Deixe menos formal",
        "Deixe a mensagem toda menos robótica",
        "Pode ajustar o tom da resposta inteira?",
        "Reescreva a resposta de um jeito mais acolhedor",
    ],
)
def test_flexible_tone(kind, request_text):
    thread, assistant, args = records(kind)
    before = args["original"]
    closing = before.splitlines()[-1]
    after = "Claro! " + before.replace(
        closing, "Vamos encontrar a melhor forma para você. Podemos seguir assim?"
    )
    fields = portal_phrase(proposal(before, after, request_text), thread)
    updated = apply_quote(thread, assistant, thread_id=args["thread_id"], **fields)
    original = assistant["context"]["active_workflow"]
    prefix = "Para pagar" if kind == "cash" else "Hoje podemos"
    expected = original.replace(closing, after.splitlines()[-1]).replace(
        prefix, "Claro! " + prefix, 1
    )
    assert updated == expected


@pytest.mark.parametrize(
    "request_text",
    [
        "Mude somente o fechamento para um tom mais gentil",
        "Seja mais simpática só na pergunta",
        "Não altere a abertura, seja mais simpática",
        "Troque apenas fechar por confirmar",
        "Deixe a primeira linha mais simpática",
        "Troque o limite para 30 parcelas",
        "",
    ],
)
def test_specific_request_keeps_original_boundary(request_text):
    thread, assistant, args = records()
    before = args["original"]
    after = "Claro! " + before.replace(QUESTION, NEW)
    with pytest.raises(Clarify):
        fields = portal_phrase(proposal(before, after, request_text), thread)
        apply_quote(thread, assistant, thread_id=args["thread_id"], **fields)


@pytest.mark.parametrize(
    "extra",
    [
        "Sem juros! ",
        "Desconto especial! ",
        "Pagamento confirmado. ",
        "Mais 3x! ",
        "Use o PIX. ",
    ],
)
def test_tone_still_protects_terms(extra):
    thread, assistant, args = records()
    before = args["original"]
    after = extra + before.replace(QUESTION, NEW)
    with pytest.raises(Clarify):
        fields = portal_phrase(proposal(before, after, "Seja mais simpática"), thread)
        apply_quote(thread, assistant, thread_id=args["thread_id"], **fields)


@pytest.mark.parametrize(
    "request_text",
    ["Seja mais simpática na pergunta", "Deixe só a pergunta mais natural"],
)
def test_tone_cannot_move_to_another_line(request_text):
    thread, _, args = records()
    before = args["original"]
    with pytest.raises(Clarify):
        portal_phrase(proposal(before, "Claro! " + before, request_text), thread)


def test_omitted_message_id_requires_one_complete_match():
    thread, _, args = records()
    body = proposal(args["original"], args["original"].replace(QUESTION, NEW), "")
    messages = thread["values"]["messages"]
    with pytest.raises(MissingOrigin):
        portal_phrase({**body, "original": QUESTION}, thread)
    messages.append({**messages[-1], "id": str(uuid4())})
    with pytest.raises(AmbiguousOrigin):
        portal_phrase(body, thread)
    body["message_id"] = args["message_id"]
    assert portal_phrase(body, thread)["message_id"] == args["message_id"]
