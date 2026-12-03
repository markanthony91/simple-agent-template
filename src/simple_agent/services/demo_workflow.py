"""Read the authorized terms of the FastCollect demonstration Workflow."""

from dataclasses import dataclass
from decimal import Decimal
import re

from simple_agent.services.identity_policy import normalized_name
from simple_agent.services.payment_quote import (
    brl,
    render_workflow_quote,
    workflow_quote_template,
)

DEFAULT_TOTAL_CENTS = 120_000
AUTHORIZED_CONDITIONS = re.compile(
    r"^## +Condições autorizadas[ \t]*\r?$([\s\S]*?)(?=^## +|\Z)",
    re.MULTILINE | re.IGNORECASE,
)
CURRENCY = re.compile(r"R\$\s*([0-9]+|[0-9]{1,3}(?:\.[0-9]{3})+),([0-9]{2})(?![0-9])")
BOLETO = re.compile(r"boleto em ([23]) parcelas")


@dataclass(frozen=True)
class DemoTerms:
    total_cents: int
    interest_free: bool = False

    @property
    def total(self) -> str:
        return brl(Decimal(self.total_cents) / 100)

    def description(self, count: int) -> str:
        if count == 1:
            return f"À vista por PIX, em 1 pagamento de {self.total}."
        amount = brl(Decimal(self.total_cents) / (100 * count))
        interest = ", sem juros" if self.interest_free else ""
        return f"Parcelado por boleto, em {count} pagamentos de {amount}{interest}."


DEFAULT_CONDITIONS = {count: DemoTerms(DEFAULT_TOTAL_CENTS) for count in (1, 2, 3)}


def _cents(text: str) -> int | None:
    amounts = CURRENCY.findall(text)
    if len(amounts) != 1:
        return None
    integer, decimals = amounts[0]
    digits = integer.replace(".", "")
    return int(digits) * 100 + int(decimals) if len(digits) <= 13 else None


def demo_conditions(workflow: str | None) -> dict[int, DemoTerms]:
    policy = AUTHORIZED_CONDITIONS.search(workflow or "")
    if not policy:
        return DEFAULT_CONDITIONS
    terms = {}
    for row in policy[1].splitlines():
        if not row.strip().startswith("|"):
            continue
        cells = [cell.strip() for cell in row.strip().strip("|").split("|")]
        if len(cells) != 3:
            continue
        label, total_text, payment_text = cells
        method = normalized_name(label)
        multiple = BOLETO.fullmatch(method)
        if method != "pix a vista" and not multiple:
            continue
        count = int(multiple[1]) if multiple else 1
        total = _cents(total_text)
        payment = _cents(payment_text)
        if not total or not payment or payment * count != total or count in terms:
            return {}
        terms[count] = DemoTerms(total, "sem juros" in normalized_name(payment_text))
    return terms


def demo_quote(
    workflow: str | None, terms: DemoTerms, count: int, name: str
) -> str | None:
    template = workflow_quote_template(workflow)
    if template is None or re.search(r"[0-9]", template):
        return None
    rendered = render_workflow_quote(template, terms.description(count), terms.total)
    if rendered is None:
        return None
    return f"{name}, {rendered[0].lower()}{rendered[1:]}"
