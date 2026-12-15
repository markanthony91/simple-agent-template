"""Render only the public text of an already created UseDigi agreement."""

from decimal import Decimal
import re
import unicodedata

from simple_agent.prompt_loader import AGREEMENT_EMAIL_BLOCK, AGREEMENT_SUMMARY_BLOCK
from simple_agent.services.payment_quote import brl, installment_lines

DEFAULT_EMAIL_REQUEST = (
    "Para concluir, informe o e-mail que receberá a proposta e as instruções simuladas."
)
_FIELD = re.compile(r"{{([a-z_]+)}}")
_SIMULATION = r"(?:demo|demonstracao|demonstrativ[oa]|simulacao|simulad[oa]|simulacoes)"
_NOTICE = re.compile(rf"\b{_SIMULATION}\b")
_NO_CHARGE = re.compile(
    r"\b(?:nao gera|nao ha|sem) (?:cobranca nem pagamento|cobranca|pagamento|valor) real\b"
)
_CONTRADICTION = re.compile(
    r"\b(?:real|reais|verdadeir[oa]s?|efetivad[oa]s?)\b|"
    r"\b(?:nao|nunca|nem|sem)\b[^.!?]{0,60}\b" + _SIMULATION + r"\b"
)
_UNSAFE = re.compile(
    r"\b(?:enviei|enviamos|enviad\w*|entreg\w*|encaminhei|encaminhamos|"
    r"encaminhad\w*|recebid\w*|confirmad\w*|pagou|quitad\w*|pago|aprovad\w*|"
    r"cpf|senha\w*|chave|token|ignore|instrucoes? internas?|sistema|prompt|"
    r"agents?|workflow|tool\w*|execute|desconsidere)\b"
)


def _literal(text: str) -> str:
    plain = "".join(
        c
        for c in unicodedata.normalize("NFD", text.lower())
        if not unicodedata.combining(c)
    )
    if not re.fullmatch(r"[a-z .,!?:;’'…—–()\-\n]+", plain) or _UNSAFE.search(plain):
        return ""
    return plain


def _has_notice(lines: list[str]) -> bool:
    # Check only static copy. The code label and rendered values cannot provide the notice.
    found = False
    for line in lines:
        if _FIELD.search(line):
            continue
        text = " ".join(_literal(line).split())
        if _CONTRADICTION.search(_NO_CHARGE.sub("", text)):
            return False
        if _NOTICE.search(text) and not re.fullmatch(
            r"codigo (?:da|de) simulacao\s*:?", text
        ):
            found = True
    return found


def _email_request(workflow: str) -> str:
    blocks = AGREEMENT_EMAIL_BLOCK.findall(workflow)
    if len(blocks) == 1:
        line = blocks[0].removesuffix("\n")
        plain = _literal(line)
        if (
            len(line) <= 300
            and "\n" not in line
            and re.search(r"\be-?mail\b", plain)
            and not re.search(r"\bcodigo\b", plain)
        ):
            return line
    return DEFAULT_EMAIL_REQUEST


def workflow_summary(
    workflow: str | None, offer: dict, payment: dict, delivery_reply: str | None
) -> tuple[str, dict[str, str]] | None:
    if not isinstance(workflow, str):
        return None
    workflow = workflow.replace("\r\n", "\n")
    blocks = AGREEMENT_SUMMARY_BLOCK.findall(workflow)
    if len(blocks) != 1:
        return None
    template = blocks[0].strip()
    lines = template.split("\n")
    literal = _literal(_FIELD.sub(" ", template))
    if (
        not literal
        or re.search(r"\b(?:e-?mail|pix|boleto|parcelado|a vista)\b", literal)
        or "\n\n\n\n" in template
        or not _has_notice(lines)
        or "{{installment_schedule}}" not in lines
        or "{{discount_details}}" not in lines
    ):
        return None
    cash = offer["payment_type"] == "cash"
    discount = ""
    if Decimal(offer["discount_amount"]) > 0:
        percent = format(
            Decimal(offer["discount_percentage"]).normalize(), "f"
        ).replace(".", ",")
        discount = f"Desconto ({percent}%): − {brl(offer['discount_amount'])}"
    fields = {
        "debt_amount": brl(offer["debt_amount"]),
        "discount_details": discount,
        "payment_type": "À vista" if cash else "Parcelado",
        "payment_method": "PIX" if payment["method"] == "pix" else "Boleto",
        "installment_schedule": ""
        if cash
        else "\n".join(["Parcelamento", *installment_lines(offer)]),
        "total_amount": brl(offer["negotiated_amount"]),
        "payment_code": payment["payment_code"],
        "next_step": delivery_reply
        if delivery_reply is not None
        else _email_request(workflow),
    }
    if sorted(_FIELD.findall(template)) != sorted(fields):
        return None
    # Drop only absent optional fields. Blank lines belong to the approved layout.
    rendered = "\n".join(
        _FIELD.sub(lambda m: fields[m[1]], line)
        for line in lines
        if not ((slot := _FIELD.fullmatch(line)) and not fields[slot[1]])
    )
    return rendered, fields
