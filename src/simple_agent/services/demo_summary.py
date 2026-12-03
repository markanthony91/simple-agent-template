from __future__ import annotations

import re
from uuid import NAMESPACE_URL, uuid5

from simple_agent.services import negotiation_presentation
from simple_agent.services.channel_console import ChannelConsoleError, request_json
from simple_agent.services.demo_workflow import (
    DEFAULT_CONDITIONS,
    DEFAULT_TOTAL_CENTS,
    AUTHORIZED_CONDITIONS,
    demo_conditions,
    demo_quote,
)
from simple_agent.services.identity_policy import (
    fastcollect_demo_cpf_step,
    normalized_name,
)
from simple_agent.services.installment_intent import InstallmentIntent, installment_intent
from simple_agent.services.payment_quote import (
    acceptance,
    natural_quote_acceptance,
    negotiation_revision,
    reply_text,
)
from simple_agent.services.session_store import SessionStore

CONDITIONS = {
    count: terms.description(count) for count, terms in DEFAULT_CONDITIONS.items()
}
SELECT_CONDITION = "Você prefere pagar à vista por PIX ou em 2 ou 3 vezes por boleto?"
ADDRESS = re.compile(
    r"(?:(?:(?:o )?meu |o )?e[- ]?mail(?: correto| novo)?(?: [ée])?(?: *: *| +)|"
    r"(?:(?:o )?correto [ée]|pode enviar para|envie para|manda para|[ée]) +)?"
    r"([a-z0-9._%+\-]+@[a-z0-9\-]+(?:\.[a-z0-9\-]+)+)[.!]?",
    re.I,
)
SENT_REPLY = "Enviei o resumo por e-mail. Posso te ajudar com mais alguma coisa?"
FAILED_REPLY = "Não consegui confirmar o envio do resumo por e-mail."
CANCEL = re.compile(r"^(?:n[aã]o(?: quero\b|[.!]?$)|cancel\w*\b|desist\w*\b)")
EMAIL_CORRECTION = re.compile(
    r"\b(?:errei|errad[oa]|corrigir|corrig[eo]|trocar|mudar|atualizar|"
    r"outro|novo|correto|reenvi\w*|mandar novamente|enviar de novo)\b"
)
EMAIL_WORD = re.compile(r"\b(?:e[- ]?mail|endere[cç]o)\b")
CORRECTION_PROMPT = "Pode me informar o e-mail correto para enviarmos o mesmo resumo?"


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


def _installment_choice(text: str) -> InstallmentIntent | None:
    return installment_intent(
        text,
        awaiting_count=not re.fullmatch(r"[0-9]{3}", text),
        installment_context=True,
        date_pending=False,
    )


def _choice_text(text: str) -> str:
    text = negotiation_revision(normalized_name(text)).strip(" .!?").removeprefix("eu ")
    return re.sub(
        r"^(?:parcelado|posso pagar|sim,? mas|(?:voce )?(?:consegue|pode) parcelar) (?=em )",
        "",
        text,
    )


def _requested_installments(text: str, default_boleto: int = 3) -> int | None:
    text = _choice_text(text)
    intent = _installment_choice(text)
    if intent and intent.kind == "choose":
        count = intent.counts[0]
        if count == 1:
            return 1 if intent.method != "boleto" else 0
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


def _presented_offer(summary: dict) -> str:
    return summary.get("presentation") or _offer_text(summary["installments"])


def _matches_offer(message, summary: dict) -> bool:
    return (
        message is not None
        and message.type == "ai"
        and reply_text(message.content) == reply_text(_presented_offer(summary))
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
    workflow = (context or {}).get("active_workflow")
    policy_from_workflow = bool(AUTHORIZED_CONDITIONS.search(workflow or ""))
    if not address and policy_from_workflow and "@" in message:
        for separator in re.finditer(r"[,;.]\s+", message):
            if address := ADDRESS.fullmatch(message[separator.end() :]):
                message = message[: separator.start()].strip()
                break
    conditions = demo_conditions(workflow)
    select_condition = (
        SELECT_CONDITION
        if set(conditions) == set(DEFAULT_CONDITIONS)
        else "Qual dessas condições funcionaria para você? "
        + " ".join(terms.description(count) for count, terms in conditions.items())
        if conditions
        else "As condições desta simulação estão indisponíveis no momento."
    )
    displayed = state.get("fastcollect_demo_summary") or {}
    if (
        displayed.get("status") == "sent"
        and EMAIL_WORD.search(message)
        and EMAIL_CORRECTION.search(message)
        and not re.search(r"\b(?:nao|não|nem|nunca)\b", message)
    ):
        with session_store.transaction(key) as session:
            summary = session.get("fastcollect_demo_summary") or {}
            if summary != displayed:
                return None
            summary["status"] = "awaiting_corrected_email"
        if not address:
            return negotiation_presentation.demo_transition(
                context, "correct_email", CORRECTION_PROMPT
            )
    default_boleto = (
        displayed.get("installments", 3)
        if displayed.get("choice") == "boleto"
        else max((count for count in conditions if count > 1), default=0)
    )
    requested = _requested_installments(message, default_boleto)
    choice_text = message
    if not displayed and re.fullmatch(r"[0-9]{3}", message):
        # Preserve the user's choice while the fictitious CPF step is in progress.
        for previous in reversed(messages[:-1]):
            if previous.type == "human":
                previous_text = reply_text(previous.content)
                if CANCEL.search(previous_text):
                    break
                if previous_text.isdecimal():
                    continue
                if previous_choice := _requested_installments(previous_text):
                    requested = previous_choice
                    break
                if choice_text == message:
                    choice_text = previous_text
    accepted = _accepts(message)
    previous = messages[-2] if len(messages) > 1 else None
    previous_offer = displayed.get("status") == "offered" and _matches_offer(
        previous, displayed
    )
    # Interpret the response outside the transaction and recheck the quote before accepting it.
    semantic_acceptance = (
        not accepted
        and context is not None
        and requested is None
        and "@" not in message
        and previous_offer
        and negotiation_presentation.interprets_explicit_acceptance(
            context, message, scope_id=5
        )
    )
    interpreted_choice = None
    if (
        context is not None
        and requested is None
        and not accepted
        and not semantic_acceptance
        and not CANCEL.search(message)
        and displayed.get("status") not in {
            "sent", "failed", "sending", "awaiting_corrected_email",
        }
    ):
        offer_count = displayed["installments"] if previous_offer else None
        intent = negotiation_presentation.interpret_demo_payment_choice(
            context, choice_text, offer_count=offer_count
        )
        if (
            offer_count is not None
            and intent == f"ACEITE_{offer_count}"
            and not re.search(
                r"\?|\b(?:n[aã]o|nem|nunca|mas|por[eé]m|se|caso|desde que)\b", message
            )
        ):
            semantic_acceptance = True
        interpreted_choice = {
            "PIX": 1,
            "BOLETO": default_boleto,
            "BOLETO_2": 2,
            "BOLETO_3": 3,
            "FORA_DAS_OPCOES": 0,
        }.get(intent)
        requested = interpreted_choice
    alternative = ""
    if requested == 0 and conditions and policy_from_workflow:
        parsed = _installment_choice(_choice_text(choice_text))
        if parsed and parsed.kind == "choose":
            count = parsed.counts[0]
            if count in conditions:
                requested = count
            elif count > 1:
                requested = max(conditions)
            if requested in conditions:
                above_limit = count > max(conditions)
                action = "installment_limit" if above_limit else "payment_alternative"
                fallback = (
                    "O número de parcelas solicitado passa do limite disponível."
                    if above_limit else "Essa combinação de pagamento não está disponível."
                )
                alternative = negotiation_presentation.demo_transition(
                    context, action, fallback
                ) + " "
    if not (displayed or requested is not None or accepted or "@" in message):
        return None
    if (
        displayed.get("status") == "awaiting_corrected_email"
        and not address
        and not CANCEL.search(message)
    ):
        return negotiation_presentation.demo_transition(
            context, "correct_email", CORRECTION_PROMPT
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
        correcting = status == "awaiting_corrected_email"
        if correcting and not address:
            if CANCEL.search(message):
                summary["status"] = "sent"
                return "Tudo bem. O resumo anterior continua registrado."
            return None
        if requested is not None and not correcting:
            if (interpreted_choice is not None or alternative) and summary != displayed:
                return _presented_offer(summary) if status == "offered" else None
            if requested not in conditions:
                session.pop("fastcollect_demo_summary", None)
                if not conditions:
                    return (
                        "As condições desta simulação estão indisponíveis no momento."
                    )
                return SELECT_CONDITION
            terms = conditions[requested]
            quote = {
                "status": "offered",
                "choice": "pix" if requested == 1 else "boleto",
                "installments": requested,
            }
            if terms.total_cents != DEFAULT_TOTAL_CENTS:
                quote["total_cents"] = terms.total_cents
            presentation = demo_quote(
                workflow, terms, requested, session["fastcollect_demo_display_name"]
            )
            if alternative or presentation or terms.total_cents != DEFAULT_TOTAL_CENTS:
                quote["presentation"] = alternative + (
                    presentation
                    or (
                        f"O total é de {terms.total}. {terms.description(requested)} "
                        "Podemos seguir com essa condição?"
                    )
                )
            session["fastcollect_demo_summary"] = quote
            return _presented_offer(quote)
        if status != "pending" and not correcting:
            if status != "offered" or not (accepted or semantic_acceptance or address):
                if CANCEL.search(message):
                    session.pop("fastcollect_demo_summary", None)
                return select_condition if accepted or address else None
            count = summary["installments"]
            if not (
                (accepted or (semantic_acceptance and summary == displayed))
                and _matches_offer(previous, summary)
            ):
                return _presented_offer(summary)
            summary["status"] = "pending"
            if not address:
                if summary.get("presentation"):
                    return (
                        f"Perfeito, {session['fastcollect_demo_display_name']}. "
                        "Qual e-mail você prefere usar para formalizarmos o resumo desta simulação?"
                    )
                return (
                    "Resumo da negociação\n"
                    "Valor total: R$ 1.200,00\n"
                    f"{CONDITIONS[count]}\n\n"
                    "Qual e-mail você prefere usar para receber o resumo?"
                )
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
        dispatch_key = key
        if correcting:
            correction_number = summary.get("correction_number", 0) + 1
            summary["correction_number"] = correction_number
            dispatch_key = f"{key}:correction:{correction_number}"
        payload = {
            "request_id": str(uuid5(NAMESPACE_URL, f"fastcollect-demo-summary:{dispatch_key}")),
            "name": session["fastcollect_demo_display_name"],
            "choice": summary["choice"],
            "to": recipient,
        }
        # Previously accepted summaries already used the default count for their method.
        if "installments" in summary:
            payload["installments"] = summary["installments"]
        if "total_cents" in summary:
            payload["total_cents"] = summary["total_cents"]
    try:
        result = request_json("/api/engine/v1/demo-summary-email", payload, scope_id=5)
        sent = result.get("status") == "accepted" and bool(result.get("provider_id"))
    except ChannelConsoleError:
        sent = False
    with session_store.transaction(key) as session:
        session["fastcollect_demo_summary"]["status"] = "sent" if sent else "failed"
    return SENT_REPLY if sent else FAILED_REPLY
