"""Recognize bounded installment requests without treating them as consent."""

import re
from dataclasses import dataclass
from typing import Literal


_NUMBERS = {
    "um": 1,
    "uma": 1,
    "dois": 2,
    "duas": 2,
    "tres": 3,
    "quatro": 4,
    "cinco": 5,
    "seis": 6,
    "sete": 7,
    "oito": 8,
    "nove": 9,
    "dez": 10,
}
_NUMBER = r"(?:[1-9][0-9]{0,2}|" + "|".join(_NUMBERS) + ")"
_UNIT = r"(?:x|×|vez(?:es)?|ve[iz]s|veiz|veses?|vzs?|parcelas?|pagamentos?)"
_COUNT = rf"(?:em )?({_NUMBER})(?:\s*{_UNIT})?"
_CHOICE = re.compile(
    rf"(?:(?:pode ser|pode se|pode|prefiro|quero(?: pagar| parcelar)?) )?"
    rf"(?:em )?(?P<count>{_NUMBER})\s*(?P<unit>{_UNIT})?"
    r"(?: (?:no|via|por|com) (?P<method>pix|boleto))?"
    r"(?: (?:da(?: pra)?|por favor))?"
)
_METHOD_CHOICE = re.compile(
    r"(?:(?:prefiro|quero|pode ser) )?(?:(?:no|via|por|com) )?(pix|boleto)"
    r"(?:[, ]+(?:por favor|pfv))?"
)
_COMPARE = re.compile(
    rf"(?:(?:quanto fica|compara|simula) )?{_COUNT} ou {_COUNT}"
    r"(?:[, ]+depende do valor)?"
)
_AMBIGUOUS = re.compile(rf"{_COUNT}[, ]+nao(?:,? (?:prefiro|quero))? {_COUNT}")
_DATE = re.compile(
    r"\b(?:dia\s+[0-9]{1,2}\b|[0-9]{1,2}/[0-9]{1,2}\b|"
    r"(?:apos|depois de) receber\b|"
    r"(?:mudar|trocar|alterar) (?:o )?vencimento\b)"
)
_INSTALLMENT = re.compile(rf"\b(?:{_NUMBER}\s*{_UNIT}|parcel\w*)\b")
_COUNT_WITH_UNIT = re.compile(rf"\b({_NUMBER})\s*{_UNIT}\b")


@dataclass(frozen=True)
class InstallmentIntent:
    kind: Literal["choose", "compare", "clarify", "date", "values_only", "clear_date"]
    counts: tuple[int, ...] = ()
    method: str | None = None


def _count(value: str) -> int:
    return int(value) if value.isascii() and value.isdecimal() else _NUMBERS[value]


def installment_intent(
    text: str,
    *,
    awaiting_count: bool,
    installment_context: bool,
    date_pending: bool,
    pending_count: int | None = None,
) -> InstallmentIntent | None:
    text = text.strip(" .!?")
    if date_pending and text in {"so os valores", "apenas os valores"}:
        return InstallmentIntent("values_only")
    if date_pending and text in {
        "sem a condicao de data",
        "aceito o vencimento padrao",
    }:
        return InstallmentIntent("clear_date")
    if (installment_context or _INSTALLMENT.search(text)) and _DATE.search(text):
        counts = _COUNT_WITH_UNIT.findall(text)
        return InstallmentIntent("date", tuple(_count(value) for value in counts))
    if installment_context or _INSTALLMENT.search(text):
        if match := _COMPARE.fullmatch(text):
            return InstallmentIntent(
                "compare", tuple(_count(value) for value in match.groups())
            )
    if installment_context and _AMBIGUOUS.fullmatch(text):
        return InstallmentIntent("clarify")
    if match := _CHOICE.fullmatch(text):
        if awaiting_count or match["unit"]:
            return InstallmentIntent(
                "choose", (_count(match["count"]),), match["method"]
            )
    if pending_count is not None:
        if method := _METHOD_CHOICE.fullmatch(text):
            return InstallmentIntent("choose", (pending_count,), method[1])
        if text in {
            "sim",
            "ok",
            "aceito",
            "pode seguir",
            "tanto faz",
            "qualquer um",
            "pix ou boleto",
            "boleto ou pix",
        }:
            return InstallmentIntent("choose", (pending_count,))
    if awaiting_count and text in {"sim", "ok", "aceito", "pode seguir", "quero"}:
        return InstallmentIntent("clarify")
    return None
