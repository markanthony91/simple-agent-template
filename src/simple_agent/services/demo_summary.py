from __future__ import annotations

import re
from uuid import NAMESPACE_URL, uuid5

from simple_agent.services.channel_console import ChannelConsoleError, request_json
from simple_agent.services.identity_policy import fastcollect_demo_cpf_step
from simple_agent.services.payment_quote import (
    acceptance,
    natural_quote_acceptance,
    reply_text,
)
from simple_agent.services.session_store import SessionStore

CONDITIONS = {
    "pix": "À vista por PIX, em 1 pagamento de R$ 1.200,00.",
    "boleto": "Parcelado por boleto, em 3 pagamentos de R$ 400,00.",
}
ADDRESS = re.compile(
    r"(?:(?:o |meu )?e[- ]?mail(?: [ée])?(?: *: *| +)|"
    r"(?:pode enviar para|envie para|manda para|[ée]) +)?"
    r"([a-z0-9._%+\-]+@[a-z0-9\-]+(?:\.[a-z0-9\-]+)+)[.!]?",
    re.I,
)
SENT_REPLY = "Enviei o resumo por e-mail. Posso te ajudar com mais alguma coisa?"
FAILED_REPLY = "Não consegui confirmar o envio do resumo por e-mail."


def _accepts(text: str) -> bool:
    return bool(
        natural_quote_acceptance(text)
        or acceptance(text)
        or re.fullmatch(
            r"(?:ok|fechou|combinado|de acordo|t[áa] bom(?: assim)?|pode fazer(?: desse jeito)?"
            r"|pode ser(?: assim)?|(?:sim[, ]+)?podemos(?: seguir(?: assim)?)?)[.!]?",
            text,
        )
    )


def _selected_condition(messages, text: str) -> str | None:
    if not _accepts(text):
        return None
    recent = [m for m in messages if m.type in {"ai", "human"}]
    if len(recent) < 2 or recent[-2].type != "ai":
        return None
    offered = reply_text(recent[-2].content)
    choices = [choice for choice in CONDITIONS if re.search(rf"\b{choice}\b", offered)]
    if len(choices) != 1 or "?" not in offered or re.search(r"\be-?mail\b", offered):
        return None
    choice = choices[0]
    return choice if ("1.200,00" if choice == "pix" else "400,00") in offered else None


def demo_summary_reply(messages, key: str) -> str | None:
    if not messages or messages[-1].type != "human":
        return None
    message = reply_text(messages[-1].content)
    session_store = SessionStore()
    address = ADDRESS.fullmatch(message.strip())
    choice = _selected_condition(messages, message)
    if not address and not choice:
        # An invalid address can be corrected within the same accepted condition.
        state = session_store.read(key)
        if (state.get("fastcollect_demo_summary") or {}).get("status") != "pending":
            return None
        if "@" in message:
            return "Pode informar seu e-mail no formato nome@exemplo.com?"
    with session_store.transaction(key) as session:
        if fastcollect_demo_cpf_step(session) != "completed":
            return None
        summary = session.get("fastcollect_demo_summary") or {}
        status = summary.get("status")
        if status in {"sent", "failed", "sending"}:
            if address:
                return (
                    "O resumo já foi enviado por e-mail. Posso te ajudar com mais alguma coisa?"
                    if status == "sent"
                    else FAILED_REPLY
                )
            return None
        if choice:
            session["fastcollect_demo_summary"] = {
                "status": "pending",
                "choice": choice,
            }
            return (
                "Resumo da negociação\n"
                "Valor total: R$ 1.200,00\n"
                f"{CONDITIONS[choice]}\n\n"
                "Qual e-mail você prefere usar para receber o resumo?"
            )
        if status != "pending":
            return None
        if not address:
            if _accepts(message):
                return "Combinado."
            if re.search(
                r"\b(?:n[aã]o|pix|boleto|parcel\w*|vista|mudar|cancel\w*|desist\w*)\b",
                message,
            ):
                session.pop("fastcollect_demo_summary", None)
            return None
        recipient = address[1].casefold()
        if len(recipient) > 254:
            return "Pode informar seu e-mail no formato nome@exemplo.com?"
        summary["status"] = "sending"
        payload = {
            "request_id": str(uuid5(NAMESPACE_URL, f"fastcollect-demo-summary:{key}")),
            "name": session["fastcollect_demo_display_name"],
            "choice": summary["choice"],
            "to": recipient,
        }
    try:
        result = request_json("/api/engine/v1/demo-summary-email", payload, scope_id=5)
        sent = result.get("status") == "accepted" and bool(result.get("provider_id"))
    except ChannelConsoleError:
        sent = False
    with session_store.transaction(key) as session:
        session["fastcollect_demo_summary"]["status"] = "sent" if sent else "failed"
    return SENT_REPLY if sent else FAILED_REPLY
