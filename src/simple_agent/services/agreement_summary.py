"""Render only the public text of an already created UseDigi agreement."""

from decimal import Decimal
import json
import re
import unicodedata

from simple_agent.prompt_loader import (
    AGREEMENT_EMAIL_BLOCK,
    AGREEMENT_LABELS_BLOCK,
    AGREEMENT_SUMMARY_BLOCK,
)
from simple_agent.services.payment_quote import brl, installment_lines

DEFAULT_EMAIL_REQUEST = (
    "Para concluir, informe o e-mail que receberá a proposta e as instruções simuladas."
)
_FIELD = re.compile(r"{{([a-z_]+)}}")
_CODE_LINE = re.compile(r"[^{}\s](?:[^{}\n]*[^{}\s])? {{payment_code}}")
_CODE_LABELS = {"boleto_code": "boleto", "pix_code": "pix"}
_NO_CHARGE = re.compile(
    r"\b(?:nao gera|nao ha|sem) (?:cobranca nem pagamento|cobranca|pagamento|valor) real\b"
)
_CONTRADICTION = re.compile(
    r"\b(?:pagamento|cobranca|boleto|pix|acordo|deposito|transacao) "
    r"(?:e |foi )?(?:real|verdadeir[oa]|efetivad[oa])\b|"
    r"\b(?:nao (?:e|se trata de)|nunca foi) (?:uma? |apenas |so )?"
    r"(?:demo|demonstracao|demonstrativ[oa]|simulacao|simulad[oa]|simulacoes)\b"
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


def _valid_copy(text: str, code_method: str | None = None) -> bool:
    literal = _literal(text)
    return (
        bool(literal)
        and not re.search(r"\b(?:e-?mail|parcelado|a vista)\b", literal)
        and all(
            method == code_method
            for method in re.findall(r"\b(?:pix|boleto)\b", literal)
        )
        and not any(
            _CONTRADICTION.search(_NO_CHARGE.sub("", " ".join(line.split())))
            for line in literal.splitlines()
        )
    )


def _labels(workflow: str) -> dict[str, str]:
    blocks = AGREEMENT_LABELS_BLOCK.findall(workflow)
    if len(blocks) != 1:
        return {}
    line = blocks[0].removesuffix("\n")
    if "\n" in line or "\r" in line:
        return {}
    try:
        # Preserve duplicate keys and distinguish JSON objects from arrays.
        pairs = json.loads(line, object_pairs_hook=tuple)
    except (ValueError, RecursionError):
        return {}
    if not isinstance(pairs, tuple):
        return {}
    labels = {}
    for key, value in pairs:
        if (
            key not in {"schedule", "installment", "entry", "discount", *_CODE_LABELS}
            or key in labels
            or not isinstance(value, str)
            or not 1 <= len(value) <= 100
            or value != value.strip()
            or "\n" in value
            or not _valid_copy(value, _CODE_LABELS.get(key))
        ):
            return {}
        labels[key] = value
    return labels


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
    if (
        not _valid_copy(_FIELD.sub(" ", template))
        or "\n\n\n\n" in template
        or "{{installment_schedule}}" not in lines
        or "{{discount_details}}" not in lines
    ):
        return None
    labels = _labels(workflow)
    cash = offer["payment_type"] == "cash"
    discount = ""
    if Decimal(offer["discount_amount"]) > 0:
        percent = format(
            Decimal(offer["discount_percentage"]).normalize(), "f"
        ).replace(".", ",")
        discount = f"{labels.get('discount', 'Desconto')} ({percent}%): − {brl(offer['discount_amount'])}"
    fields = {
        "debt_amount": brl(offer["debt_amount"]),
        "discount_details": discount,
        "payment_type": "À vista" if cash else "Parcelado",
        "payment_method": "PIX" if payment["method"] == "pix" else "Boleto",
        "installment_schedule": ""
        if cash
        else "\n".join(
            [
                labels.get("schedule", "Parcelamento"),
                *installment_lines(
                    offer,
                    entry=labels.get("entry", "Entrada"),
                    installment=labels.get("installment", "parcela"),
                ),
            ]
        ),
        "total_amount": brl(offer["negotiated_amount"]),
        "payment_code": payment["payment_code"],
        "next_step": delivery_reply
        if delivery_reply is not None
        else _email_request(workflow),
    }
    if sorted(_FIELD.findall(template)) != sorted(fields):
        return None
    # A method-specific override changes only the literal before the code.
    code_label = labels.get(f"{payment['method']}_code")
    if code_label:
        lines = [
            code_label + " {{payment_code}}" if _CODE_LINE.fullmatch(line) else line
            for line in lines
        ]
    # Drop only absent optional fields. Blank lines belong to the approved layout.
    rendered = "\n".join(
        _FIELD.sub(lambda m: fields[m[1]], line)
        for line in lines
        if not ((slot := _FIELD.fullmatch(line)) and not fields[slot[1]])
    )
    return rendered, fields
