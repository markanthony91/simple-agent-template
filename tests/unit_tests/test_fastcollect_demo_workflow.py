import pytest
from langchain_core.messages import AIMessage, HumanMessage

from simple_agent.services import demo_summary, negotiation_presentation
from simple_agent.services.demo_workflow import demo_conditions, demo_quote
from simple_agent.services.session_store import SessionStore


WORKFLOW = """# FastCollect
## Condições autorizadas

| Condição | Total | Pagamentos |
| --- | --- | --- |
| PIX à vista | R$ 1.800,00 | 1 pagamento de R$ 1.800,00 |
| Boleto em 2 parcelas | R$ 1.800,00 | 2 pagamentos de R$ 900,00, sem juros |

## Proposta

```installment-quote
O total da proposta é de {{total_amount}}. {{installment_terms}} Podemos fechar nessas condições?
```
"""


def test_demo_workflow_supplies_authorized_total_and_quote_format():
    conditions = demo_conditions(WORKFLOW)
    assert set(conditions) == {1, 2}
    assert conditions[2].total_cents == 180000
    assert demo_quote(WORKFLOW, conditions[2], 2, "Pessoa") == (
        "Pessoa, o total da proposta é de R$ 1.800,00. "
        "Parcelado por boleto, em 2 pagamentos de R$ 900,00, sem juros. "
        "Podemos fechar nessas condições?"
    )


@pytest.mark.parametrize("payment", ["R$ 950,00", "R$ 9.00,00"])
def test_demo_workflow_rejects_inconsistent_approved_amounts(payment):
    assert demo_conditions(WORKFLOW.replace("R$ 900,00", payment)) == {}


@pytest.mark.parametrize("with_address", [False, True])
def test_demo_explains_limit_then_resends_accepted_terms_to_corrected_email(
    tmp_path, monkeypatch, with_address
):
    sessions = SessionStore(tmp_path)
    key = "fastcollect-demo-correction"
    sessions.ensure_unbound(key, 5, "fastcollect")
    with sessions.transaction(key) as session:
        session.update(
            portfolio_scope_id=5,
            fastcollect_demo_cpf_step="completed",
            fastcollect_demo_display_name="Lia",
        )
    monkeypatch.setattr(demo_summary, "SessionStore", lambda: sessions)
    dispatched = []
    drafts = []

    def draft(context, instruction, data, **kwargs):
        assert data == {}
        drafts.append(instruction)
        if "correção" in instruction:
            return "Claro, Lia. Qual é o e-mail correto para o resumo?"
        return "Essa quantidade de parcelas fica acima do limite disponível."

    def dispatch(path, payload, *, scope_id):
        assert path == "/api/engine/v1/demo-summary-email" and scope_id == 5
        dispatched.append(payload)
        return {"status": "accepted", "provider_id": "provider-test"}

    monkeypatch.setattr(negotiation_presentation, "_generate", draft)
    monkeypatch.setattr(demo_summary, "request_json", dispatch)
    messages = []

    def send(text):
        messages.append(HumanMessage(content=text))
        reply = demo_summary.demo_summary_reply(
            messages, key, context={"active_workflow": WORKFLOW}
        )
        if reply:
            messages.append(AIMessage(content=reply))
        return reply

    offer = send("voce consegue parcelar em 5 vezes ?")
    assert offer.startswith("Essa quantidade de parcelas fica acima do limite disponível.")
    assert "2 pagamentos de R$ 900,00" in offer
    assert "Qual e-mail" in send("podemos fechar")
    assert send("errado@example.test") == demo_summary.SENT_REPLY
    assert send("sim") is None
    assert "já foi enviado" in send("novo@example.test")
    assert len(dispatched) == 1
    correction = "eu errei o email, posso te mandar novamente ?"
    if with_address:
        assert send(correction + ", o correto é novo@example.test") == demo_summary.SENT_REPLY
        assert len(drafts) == 1
    else:
        assert send(correction) == "Claro, Lia. Qual é o e-mail correto para o resumo?"
        assert len(drafts) == 2
        assert len(dispatched) == 1
        assert send("o correto é novo@example.test") == demo_summary.SENT_REPLY
    assert len(dispatched) == 2
    original, corrected = dispatched
    assert corrected["to"] == "novo@example.test"
    assert original["request_id"] != corrected["request_id"]
    assert original["installments"] == corrected["installments"] == 2
    assert original["total_cents"] == corrected["total_cents"] == 180000
    assert "já foi enviado" in send("novo@example.test")
    assert len(dispatched) == 2
    assert "@example.test" not in str(sessions.read(key))
