"""Bind a confirmation to the exact quote shown in the previous turn."""

from decimal import Decimal, InvalidOperation
import re
from typing import Any


def brl(value: Any) -> str:
    try:
        number = Decimal(str(value)).quantize(Decimal("0.01"))
    except (InvalidOperation, ValueError):
        return "valor indisponível"
    whole, cents = f"{number:,.2f}".split(".")
    return f"R$ {whole.replace(',', '.')},{cents}"


def summary(offer: dict, method: str) -> str:
    cash = offer["payment_type"] == "cash"
    lines = [
        "**Resumo da sua negociação**",
        f"Valor da dívida: **{brl(offer['debt_amount'])}**",
    ]
    has_discount = Decimal(offer["discount_amount"]) > 0
    if has_discount:
        percentage = format(
            Decimal(offer["discount_percentage"]).normalize(), "f"
        ).replace(".", ",")
        label = "Desconto à vista" if cash else "Desconto"
        lines.append(f"{label} ({percentage}%): − **{brl(offer['discount_amount'])}**")
    lines.extend(
        [
            f"**Valor final: {brl(offer['negotiated_amount'])}**",
            "Forma de pagamento: **À vista**"
            if cash
            else "Forma de pagamento: **Parcelado**",
            f"Método: **{'PIX' if method == 'pix' else 'Boleto'}**",
        ]
    )
    if not cash:
        lines = [
            "Resumo da sua negociação",
            "",
            f"Valor da dívida: {brl(offer['debt_amount'])}",
        ]
        if has_discount:
            lines.append(f"Desconto ({percentage}%): − {brl(offer['discount_amount'])}")
        lines.extend(
            [
                "Forma de pagamento: Parcelado",
                f"Método: {'PIX' if method == 'pix' else 'Boleto'}",
                "",
                "Parcelamento",
            ]
        )
        for index, amount in enumerate(offer["installment_schedule"], 1):
            label = (
                "Entrada (1ª parcela)"
                if index == 1 and Decimal(offer.get("down_payment_amount", "0")) > 0
                else f"{index}ª parcela"
            )
            lines.append(f"{label}: {brl(amount)}")
        lines.extend(["", f"Total da negociação: {brl(offer['negotiated_amount'])}"])
    if has_discount:
        ending = " pagando à vista" if cash else ""
        lines.append(f"**Você economiza {brl(offer['discount_amount'])}{ending}.**")
    return "\n".join(lines)


def preview(offer: dict, method: str) -> str:
    return summary(offer, method) + (
        "\n\nSimulação. Para fechar nestas condições, responda “Confirmo o acordo”."
    )


def reply_text(content) -> str:
    """Use only text from the user, including the web chat block format."""
    if isinstance(content, list):
        if not all(
            isinstance(v, dict)
            and v.get("type") == "text"
            and isinstance(v.get("text"), str)
            for v in content
        ):
            return ""
        content = " ".join(v["text"] for v in content)
    return " ".join(content.casefold().split()) if isinstance(content, str) else ""


def acceptance(text):
    return re.fullmatch(
        r"(?:sim[, ]+)?(?:confirmo|aceito)(?P<subject> (?:o|este|esse) acordo| (?:a|esta|essa) proposta)?[.!]?",
        text,
    )


def resumes_refusal(text: str) -> bool:
    """Catch a request to proceed with the same rejected terms, not a new request."""
    return bool(
        re.fullmatch(
            r"(?:(?:sim|ok|certo|pode ser|vamos|pode continuar|pode seguir)"
            r"|(?:e )?(?:se eu |posso |podemos |quero |como )(?:prosseguir|continuar|seguir|resolver|fechar)"
            r"(?: assim| agora| com isso| dessa forma| desse jeito| nessas condicoes)?"
            r"(?:[, ]+(?:da (?:para|pra) resolver|o que acontece))?"
            r"|(?:e )?(?:quais (?:sao )?(?:as )?(?:minhas )?(?:outras? )?(?:opcoes|alternativas)"
            r"|qual (?:e )?a (?:alternativa|opcao)|qual (?:e )?o proximo passo|como (?:fica|podemos resolver)(?: agora)?))"
            r"[.!?]*",
            text,
        )
    )


def confirmed_quote(messages, message_id, pending) -> bool:
    """Only a standalone affirmative following the server-rendered terms can settle."""
    if not pending or not message_id:
        return False
    history = iter(reversed(messages))
    latest = next((m for m in history if m.type == "human"), None)
    shown = next(history, None)
    if (
        latest is None
        or latest.id != message_id
        or not acceptance(reply_text(latest.content))
        or shown is None
        or shown.type != "ai"
    ):
        return False
    offer = pending["offer"]
    source_id = offer.get("source_message_id")
    if not source_id or source_id == message_id:
        return False
    return (
        shown.additional_kwargs.get("payment_quote_id") == offer["offer_id"]
        and shown.content == preview(offer, pending["method"])
        and next((m.id for m in history if m.type == "human"), None) == source_id
    )
