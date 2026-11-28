import json

import pytest
from langchain_core.messages import HumanMessage, ToolMessage

from simple_agent.services.public_faq import public_faq_reads


QUESTION = "Qual o prazo histórico e vigente da Consulta Lume?"
ENABLED = {"okf_search", "okf_read"}
BRANCH = "INSTITUTIONS/aurora"
BODY = "Consulta Lume. Prazo vigente de 45 dias. Prazo anterior de 30 dias."


@pytest.fixture
def session(isolated, monkeypatch):
    monkeypatch.setenv("OKF_PUBLIC_FAQ_SCOPES", "7")
    monkeypatch.setenv("OKF_RAW_PILOT_SCOPE_ID", "7")
    state = {
        "portfolio_scope_id": 7,
        "snapshot_id": "portfolio-7-synthetic",
        "fixture": {"institution": "aurora", "product": "piloto"},
        "receipts": {},
    }
    return state, isolated.bundles_root / state["snapshot_id"]


def document(folder, path, meta="", body=BODY):
    filename = folder / path
    filename.parent.mkdir(parents=True, exist_ok=True)
    filename.write_text(
        "---\ntype: Knowledge\nstatus: published\neffective_from: 2020-01-01\n"
        + meta
        + "---\n"
        + body,
        encoding="utf-8",
    )


def test_reads_authorized_current_source_with_history_and_no_receipt(session):
    state, folder = session
    document(folder, BRANCH + "/consulta.md")
    document(folder, "INSTITUTIONS/aurora-rival/consulta.md", body=BODY + " RIVAL")
    document(folder, "GLOBAL/faq.md", body="Horário de atendimento do chat.")
    evidence = public_faq_reads([HumanMessage(QUESTION)], state, ENABLED)
    assert len(evidence) == 2
    call, reply = evidence
    assert call.tool_calls[0]["id"] == reply.tool_call_id
    assert reply.name == "okf_read"
    assert json.loads(reply.content) == {
        "path": BRANCH + "/consulta.md",
        "snapshot": state["snapshot_id"],
        "published_body": BODY,
    }
    assert not state["receipts"]


@pytest.mark.parametrize(
    "field,value",
    [
        ("status", "draft"),
        ("status", "revoked"),
        ("type", "Policy"),
        ("effective_from", "2999-01-01"),
        ("effective_to", "2000-01-01"),
        ("visibility", "internal"),
        ("audience", "operators"),
    ],
)
def test_ineligible_document_returns_to_normal_flow(session, field, value):
    state, folder = session
    p = folder / BRANCH / "consulta.md"
    document(folder, BRANCH + "/consulta.md")
    lines = [
        line for line in p.read_text().splitlines() if not line.startswith(field + ":")
    ]
    lines.insert(1, f"{field}: {value}")
    p.write_text("\n".join(lines))
    assert not public_faq_reads([HumanMessage(QUESTION)], state, ENABLED)


@pytest.mark.parametrize(
    "question",
    [
        "Qual o prazo do meu saldo?",
        "Não quero prazo, quero alterar a negociação",
        "Em qual horário posso pagar o boleto?",
        "Qual o protocolo da conta de terceiro?",
        "Olá!",
    ],
)
def test_account_negation_and_unrelated_input_fall_back(session, question):
    state, folder = session
    document(folder, BRANCH + "/consulta.md")
    assert not public_faq_reads([HumanMessage(question)], state, ENABLED)


def test_both_tools_pilot_scope_and_bound_snapshot_required(session, monkeypatch):
    state, folder = session
    document(folder, BRANCH + "/consulta.md")
    msgs = [HumanMessage(QUESTION)]
    for tools in [{"okf_read"}, {"okf_search"}, set()]:
        assert not public_faq_reads(msgs, state, tools)
    assert not public_faq_reads(msgs, dict(state, unbound_session=True), ENABLED)
    assert not public_faq_reads(
        msgs, dict(state, snapshot_id="portfolio-2-other"), ENABLED
    )
    assert not public_faq_reads(msgs, dict(state, portfolio_scope_id=2), ENABLED)
    assert not public_faq_reads(
        [ToolMessage(QUESTION, tool_call_id="a")], state, ENABLED
    )
    monkeypatch.delenv("OKF_PUBLIC_FAQ_SCOPES")
    assert not public_faq_reads(msgs, state, ENABLED)
