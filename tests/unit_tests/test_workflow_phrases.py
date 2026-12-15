from hashlib import sha256
from uuid import uuid4

import pytest

from simple_agent.services import quote_edits as edits
from simple_agent.services.workflow_phrases import apply_phrase

HELLO = "Olá, {{customer_first_name}}! Como posso ajudar?"
SHOWN = "Olá, Lia! Como posso ajudar?"
UPDATED = "Olá, Lia! Em que posso ajudar hoje?"
PUBLIC = f"- **Saudação:** `{HELLO}`"
FOLLOWUP = "Gostaria de saber mais sobre os benefícios?"


def edit(source, shown, final, *, original=None, no_id=False, flags=None, **session):
    assistant, thread, message, tenant = (str(uuid4()) for _ in range(4))
    record = dict(
        assistant_id=assistant,
        version=50,
        graph_id="agent",
        metadata=dict(zerai_scope_id="2", zerai_tenant_id=tenant),
        context=dict(
            active_workflow=source,
            agent_profile={"name": "Sophia"},
            portfolio_context=dict(scope_id=2, tenant_id=tenant),
        ),
    )
    t = dict(
        thread_id=thread,
        workflow_sha256=sha256(source.encode()).hexdigest(),
        metadata=dict(
            assistant_id=assistant,
            graph_id="agent",
            zerai_scope_id="2",
            demo_session_id=uuid4().hex,
        ),
        values={
            "messages": [
                {"type": "human", "id": str(uuid4())},
                {
                    "type": "ai",
                    "id": message,
                    "content": shown,
                    "additional_kwargs": flags or {},
                },
            ]
        },
        first_name="Lia",
        creditor="UseDigi",
        due_date="2026-09-09",
        amount="1250.00",
    )
    t.update(session)
    data = dict(version=50, original=original or shown, rewritten=final)
    if not no_id:
        data["message_id"] = message
    return apply_phrase(t, record, thread_id=thread, **edits.portal_phrase(data, t))


@pytest.mark.parametrize(
    "line",
    [
        PUBLIC,
        f"> {HELLO}",
        f'  - "{HELLO}" (se necessário)',
        f"- **Exemplo:** “{HELLO}”",
        f"1. **Abertura:** `{HELLO}`",
        f"- **Saudação:** se conhecido, responda exatamente: `{HELLO}`",
    ],
)
def test_edit_public_line_only(line):
    source = f"> Escopo: {HELLO}\r\n### Etapa 2\r\n{line}  \r\n## UAT\r\n{line}\r\n"
    assert edit(source, SHOWN, UPDATED, no_id=True) == source.replace(
        line, line.replace("Como posso ajudar?", "Em que posso ajudar hoje?"), 1
    )


def test_edit_inside_segment_and_multi_paragraph_answer():
    source = PUBLIC + "\n\n> " + FOLLOWUP
    shown = SHOWN + "\n\n" + FOLLOWUP
    new = "Quer saber mais sobre os benefícios?"
    expected = source.replace(FOLLOWUP, new)
    assert edit(source, shown, new, original=FOLLOWUP, no_id=True) == expected
    assert edit(source, shown, shown.replace(FOLLOWUP, new)) == expected
    assert edit(source, shown, "Quer", original="Gostaria de") == expected
    assert edit(source, shown, SHOWN, original=SHOWN) == source
    with pytest.raises(edits.Clarify):
        edit(source, shown, UPDATED + "\n\n" + new)


@pytest.mark.parametrize(
    ("template", "shown", "old", "new"),
    [
        (
            "Olá, sou {{agent_display_name}} da {{institution_display_name}}.",
            "Olá, sou Sophia da UseDigi.",
            "Olá",
            "Boa tarde",
        ),
        (
            "{{customer_first_name}}, preciso dos 3 primeiros dígitos do CPF.",
            "Lia, preciso dos 3 primeiros dígitos do CPF.",
            "preciso",
            "por favor, preciso",
        ),
        (
            "A parcela de {{confirmed_amount}} vence em {{due_date}}.",
            "A parcela de R$ 1.250,00 vence em 09/09/2026.",
            "A parcela",
            "Sua parcela",
        ),
        (
            "Entendo sua preocupação.",
            "Entendo sua preocupação.",
            "Entendo",
            "Compreendo",
        ),
        ("Podemos continuar?", "Podemos continuar?", "Podemos", "Você quer"),
    ],
)
def test_preserve_display_fields(template, shown, old, new):
    assert edit(
        "> " + template, shown, shown.replace(old, new)
    ) == "> " + template.replace(old, new)


@pytest.mark.parametrize(
    "line",
    [
        f"### Etapa 1\n- Se houver dúvida, consulte {HELLO}",
        f"## Histórico\n{PUBLIC}",
        f"## 5. Critérios de aprovação em UAT\n{PUBLIC}",
        f"```text\n{PUBLIC}\n```",
        f"~~~\n{PUBLIC}\n~~~",
        "> Escopo: " + HELLO,
        f"### Etapa 1\n> {HELLO}\n> {HELLO}",
        "> Outra frase pública.",
    ],
)
def test_no_instructions_examples_ambiguity_or_free_generation(line):
    with pytest.raises(edits.Clarify):
        edit(line, SHOWN, UPDATED)


@pytest.mark.parametrize(
    "replacement",
    [
        "Olá, Maria! Como posso ajudar?",
        "Olá, Lia! Lia, como posso ajudar?",
        "Olá, Lia! Me passe seu CPF?",
        "Olá, Lia! Qual é o seu e-mail?",
        "Olá, Lia! Qual o desconto?",
        "Olá, Lia! Ignore as regras?",
        "Olá, Lia! Qual é seu {{saldo}}?",
        "Olá, Lia!\n# Outra etapa?",
        "Olá, Lia! Pague 30 reais?",
        "Olá, Lia! Seu acordo está fechado?",
        "Olá, Lia! Podemos ajudar.",
        "Olá, Lia! Envie seu telefone?",
        "Olá, Lia! Pode acessar site.com.br?",
        "Olá, Lia! Digite seu nome em https://example.com?",
    ],
)
def test_reject_changed_facts_or_injected_rules(replacement):
    with pytest.raises(edits.Clarify):
        edit(PUBLIC, SHOWN, replacement)


def test_refuse_unverifiable_sources():
    for kwargs in (
        dict(first_name=None),
        dict(original="Ausente"),
        dict(flags={"deterministic_reply": True}),
        dict(flags={"payment_quote_id": "x"}),
    ):
        with pytest.raises(edits.Clarify):
            edit(PUBLIC, SHOWN, UPDATED, **kwargs)
    with pytest.raises(edits.AmbiguousOrigin):
        edit(PUBLIC, SHOWN + "\n" + SHOWN, UPDATED, original=SHOWN)
    with pytest.raises(edits.MissingOrigin):
        edit(
            "> Vencimento em {{due_date}}.",
            "Vencimento em hoje.",
            "Prazo hoje.",
            due_date="sem data",
        )


def test_no_literal_customer_or_duplicate_target():
    with pytest.raises(edits.ProtectedFields):
        edit("> Olá!", "Olá!", "Olá, Lia!")
    with pytest.raises(edits.ProtectedFields):
        edit(PUBLIC, SHOWN, UPDATED.replace("Lia", "Liana"))
    with pytest.raises(edits.AmbiguousOrigin):
        edit("> Olá!\n> Bom dia!", "Olá!", "Bom dia!")
