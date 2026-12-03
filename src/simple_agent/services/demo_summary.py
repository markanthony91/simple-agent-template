from __future__ import annotations

import re
from uuid import NAMESPACE_URL, uuid5

from simple_agent.services import negotiation_presentation
from simple_agent.services.channel_console import ChannelConsoleError, request_json
from simple_agent.services.identity_policy import (
    fastcollect_demo_cpf_step,
    normalized_name,
)
from simple_agent.services.installment_intent import installment_intent
from simple_agent.services.payment_quote import (
    acceptance,
    natural_quote_acceptance,
    negotiation_revision,
    reply_text,
)
from simple_agent.services.session_store import SessionStore

CONDITIONS = {
    1: "À vista por PIX, em 1 pagamento de R$ 1.200,00.",
    2: "Parcelado por boleto, em 2 pagamentos de R$ 600,00.",
    3: "Parcelado por boleto, em 3 pagamentos de R$ 400,00.",
}
SELECT_CONDITION = "Você prefere pagar à vista por PIX ou em 2 ou 3 vezes por boleto?"
ADDRESS = re.compile(
    r"(?:(?:o |meu )?e[- ]?mail(?: [ée])?(?: *: *| +)|"
    r"(?:pode enviar para|envie para|manda para|[ée]) +)?"
    r"([a-z0-9._%+\-]+@[a-z0-9\-]+(?:\.[a-z0-9\-]+)+)[.!]?",
    re.I,
)
SENT_REPLY = "Enviei o resumo por e-mail. Posso te ajudar com mais alguma coisa?"
FAILED_REPLY = "Não consegui confirmar o envio do resumo por e-mail."
CANCEL = re.compile(r"^(?:n[aã]o(?: quero\b|[.!]?$)|cancel\w*\b|desist\w*\b)")


def _accepts(text: str) -> bool:
    return bool(
        natural_quote_acceptance(text)
        or acceptance(text)
        or re.fullmatch(
            r"(?:ok|fechou|combinado|de acordo|t[áa] bom(?: assim)?|pode fazer(?: desse jeito)?"
            r"|pode ser(?: assim)?|(?:sim[, ]+)?podemos(?: seguir(?: assim)?)?"
            r"|(?:sim[, ]+)?(?:podemos|pode|vamos|quero) fechar"
            r"(?: (?:o acordo|a proposta|nessas condi[cç][õo]es))?)[.!]?",
            text,
        )
    )


def _requested_installments(text: str, default_boleto: int = 3) -> int | None:
    text = negotiation_revision(normalized_name(text)).strip(" .!?").removeprefix("eu ")
    intent = installment_intent(
        text,
        awaiting_count=not re.fullmatch(r"[0-9]{3}", text),
        installment_context=True,
        date_pending=False,
    )
    if intent and intent.kind == "choose":
        count = intent.counts[0]
        return count if count in (2, 3) and intent.method != "pix" else 0
    prefix = r"(?:(?:quero|prefiro|pode ser)(?: pagar)? )?"
    if re.fullmatch(
        prefix + r"(?:a vista(?: (?:no|via|por) pix)?|(?:no |via |por )?pix)", text
    ):
        return 1
    if re.fullmatch(
        prefix + r"(?:parcelar|parcelado|(?:no |via |por )?boleto(?: parcelado)?)", text
    ):
        return default_boleto
    return None


def _offer_text(installments: int) -> str:
    return f"O total é de R$ 1.200,00. {CONDITIONS[installments]} Podemos seguir com essa condição?"


def _matches_offer(message, installments: int) -> bool:
    return (
        message is not None
        and message.type == "ai"
        and reply_text(message.content) == reply_text(_offer_text(installments))
    )


def demo_summary_reply(
    messages, key: str, *, context: dict | None = None
) -> str | None:
    if not messages or messages[-1].type != "human":
        return None
    message = reply_text(messages[-1].content)
    session_store = SessionStore()
    state = session_store.read(key)
    if fastcollect_demo_cpf_step(state) != "completed":
        return None
    address = ADDRESS.fullmatch(message)
    displayed = state.get("fastcollect_demo_summary") or {}
    default_boleto = (
        displayed.get("installments", 3) if displayed.get("choice") == "boleto" else 3
    )
    requested = _requested_installments(message, default_boleto)
    if not displayed and re.fullmatch(r"[0-9]{3}", message):
        # Preserve the user's choice while the fictitious CPF step is in progress.
        for previous in reversed(messages[:-1]):
            if previous.type == "human":
                previous_text = reply_text(previous.content)
                if CANCEL.search(previous_text):
                    break
                if not previous_text.isdecimal() and (
                    previous_choice := _requested_installments(previous_text)
                ):
                    requested = previous_choice
                    break
    accepted = _accepts(message)
    if not (displayed or requested is not None or accepted or "@" in message):
        return None
    previous = messages[-2] if len(messages) > 1 else None
    # Interpret the response outside the transaction and recheck the quote before accepting it.
    semantic_acceptance = (
        not accepted
        and context is not None
        and requested is None
        and "@" not in message
        and displayed.get("status") == "offered"
        and _matches_offer(previous, displayed["installments"])
        and negotiation_presentation.interprets_explicit_acceptance(
            context, message, scope_id=5
        )
    )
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
        if requested is not None:
            if requested == 0:
                session.pop("fastcollect_demo_summary", None)
                return SELECT_CONDITION
            session["fastcollect_demo_summary"] = {
                "status": "offered",
                "choice": "pix" if requested == 1 else "boleto",
                "installments": requested,
            }
            return _offer_text(requested)
        if status != "pending":
            if status == "offered" and (accepted or semantic_acceptance or address):
                count = summary["installments"]
                if not (
                    (accepted or (semantic_acceptance and summary == displayed))
                    and _matches_offer(previous, count)
                ):
                    return _offer_text(count)
                summary["status"] = "pending"
                return (
                    "Resumo da negociação\n"
                    "Valor total: R$ 1.200,00\n"
                    f"{CONDITIONS[count]}\n\n"
                    "Qual e-mail você prefere usar para receber o resumo?"
                )
            if CANCEL.search(message):
                session.pop("fastcollect_demo_summary", None)
            return SELECT_CONDITION if accepted or address else None
        if not address:
            if "@" in message:
                return "Pode informar seu e-mail no formato nome@exemplo.com?"
            if accepted:
                return "Combinado."
            if CANCEL.search(message):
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
        # Previously accepted summaries already used the default count for their method.
        if "installments" in summary:
            payload["installments"] = summary["installments"]
    try:
        result = request_json("/api/engine/v1/demo-summary-email", payload, scope_id=5)
        sent = result.get("status") == "accepted" and bool(result.get("provider_id"))
    except ChannelConsoleError:
        sent = False
    with session_store.transaction(key) as session:
        session["fastcollect_demo_summary"]["status"] = "sent" if sent else "failed"
    return SENT_REPLY if sent else FAILED_REPLY
