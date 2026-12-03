import pytest

from simple_agent.services.demo_workflow import demo_conditions, demo_quote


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
