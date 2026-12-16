"""Bind a confirmation to the exact quote shown in the previous turn."""

from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from hashlib import sha256
from itertools import groupby
import json
import re
from typing import Any

from simple_agent.prompt_loader import CASH_QUOTE_BLOCK, INSTALLMENT_QUOTE_BLOCK
from simple_agent.services import negotiation_presentation
from simple_agent.services.session_store import portfolio_context


EMAIL_RE = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)+")
QUOTE_EMAIL_CONFIRMATION = (
    "Recebi seu e-mail. Você confirma a proposta apresentada e autoriza "
    "o envio do resumo para esse endereço?"
)
USEDIGI_QUOTE_CONFIRMATION = "Você quer seguir com a proposta nessas condições?"


def brl(value: Any) -> str:
    try:
        number = Decimal(str(value)).quantize(Decimal("0.01"))
    except (InvalidOperation, ValueError):
        return "valor indisponível"
    whole, cents = f"{number:,.2f}".split(".")
    return f"R$ {whole.replace(',', '.')},{cents}"


def installment_lines(
    offer: dict, *, entry: str = "Entrada", installment: str = "parcela"
) -> list[str]:
    lines = []
    for index, amount in enumerate(offer["installment_schedule"], 1):
        label = (
            f"{entry} (1ª {installment})"
            if index == 1 and Decimal(offer.get("down_payment_amount", "0")) > 0
            else f"{index}ª {installment}"
        )
        lines.append(f"{label}: {brl(amount)}")
    return lines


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
        lines.extend(installment_lines(offer))
        lines.extend(["", f"Total da negociação: {brl(offer['negotiated_amount'])}"])
    if has_discount:
        ending = " pagando à vista" if cash else ""
        lines.append(f"**Você economiza {brl(offer['discount_amount'])}{ending}.**")
    return "\n".join(lines)


def preview(
    offer: dict,
    method: str,
    *,
    natural: bool = False,
    invite: bool = True,
    scope_id: int | None = None,
) -> str:
    if natural:
        if offer["payment_type"] == "cash":
            label = "Pix" if method == "pix" else "boleto"
            total = brl(offer["negotiated_amount"])
            discount = Decimal(offer["discount_amount"])
            condition = (
                f"com {brl(discount)} de desconto" if discount else "sem desconto"
            )
            reply = f"Nesta simulação, o valor à vista via {label} fica em **{total}**, {condition}."
            return reply + (" Quer seguir com esse valor?" if invite else "")
        reply = summary(offer, method).replace(
            "Resumo da sua negociação", "Simulação do parcelamento", 1
        )
        return reply + ("\n\nQuer seguir nessas condições?" if invite else "")
    if scope_id == 2:
        return (
            summary(offer, method)
            + "\n\nSimulação. Se quiser seguir, confirme esta proposta."
        )
    return summary(offer, method) + (
        "\n\nSimulação. Para fechar nestas condições, responda “Confirmo o acordo”."
    )


def workflow_installment_preview(
    offer: dict, method: str, context: dict | None, *, compact_rounding: bool = False
) -> str | None:
    workflow = context.get("active_workflow") if isinstance(context, dict) else None
    if offer["payment_type"] != "installment" or not isinstance(workflow, str):
        return None
    template = workflow_quote_template(workflow)
    if template is None:
        return None

    schedule = offer["installment_schedule"]
    method_label = "PIX" if method == "pix" else "Boleto"
    terms = f"{method_label} em "
    if Decimal(offer.get("down_payment_amount", "0")) > 0:
        terms = f"{method_label} com entrada de {brl(schedule[0])} + "
        schedule = schedule[1:]
    installment_terms = None
    if compact_rounding and len(schedule) > 1:
        amounts = [Decimal(str(amount)) for amount in schedule]
        cent = Decimal("0.01")
        if max(amounts) - min(amounts) == cent:
            average = (sum(amounts) / len(amounts)).quantize(
                cent, rounding=ROUND_HALF_UP
            )
            installment_terms = (
                f"{len(amounts)} parcelas de aproximadamente {brl(average)}"
            )
    terms += installment_terms or " + ".join(
        f"{sum(1 for _ in payments)}x de {amount}"
        for amount, payments in groupby(map(brl, schedule))
    )
    return render_workflow_quote(template, terms, brl(offer["negotiated_amount"]))


_QUOTE_PLACEHOLDER = re.compile(r"\{\{\s*([a-z_]+)\s*\}\}")


def workflow_quote_template(workflow: str | None, *, cash: bool = False) -> str | None:
    if not isinstance(workflow, str):
        return None
    block = CASH_QUOTE_BLOCK if cash else INSTALLMENT_QUOTE_BLOCK
    blocks = block.findall(workflow)
    if len(blocks) != 1:
        return None
    template = blocks[0].strip()
    placeholders = set(_QUOTE_PLACEHOLDER.findall(template))
    if cash:
        required = {"payment_method", "total_amount"}
        optional = {"debt_amount", "discount_amount", "discount_percentage"}
    else:
        required = {"installment_terms", "total_amount"}
        optional = set()
    return template if required <= placeholders <= required | optional else None


def _render_quote_fields(template: str, values: dict[str, str]) -> str | None:
    rendered = _QUOTE_PLACEHOLDER.sub(lambda match: values[match[1]], template)
    if "{{" in rendered or "}}" in rendered:
        return None
    return rendered


def render_workflow_quote(template: str, terms: str, total: str) -> str | None:
    return _render_quote_fields(
        template, {"installment_terms": terms, "total_amount": total}
    )


def workflow_payment_preview(offer, method, context, *, scope_id) -> str | None:
    if offer["payment_type"] != "cash":
        return workflow_installment_preview(
            offer, method, context, compact_rounding=scope_id == 2
        )
    if scope_id != 2 or not isinstance(context, dict):
        return None
    template = workflow_quote_template(context.get("active_workflow"), cash=True)
    if template is None:
        return None
    return _render_quote_fields(
        template,
        {
            "payment_method": "PIX" if method == "pix" else "Boleto",
            "total_amount": brl(offer["negotiated_amount"]),
            "debt_amount": brl(offer["debt_amount"]),
            "discount_amount": brl(offer["discount_amount"]),
            "discount_percentage": format(
                Decimal(offer["discount_percentage"]).normalize(), "f"
            ).replace(".", ","),
        },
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


_QUOTE_WITHDRAWAL = re.compile(
    r"(?:(?:na verdade|olha|calma)[, ]+)?(?:eu )?"
    r"(?:n[aã]o (?:falei|perguntei|estou falando) (?:sobre|de|em) "
    r"(?:parcelamento|proposta|negocia[cç][aã]o|acordo)"
    r"|n[aã]o (?:pedi|solicitei|quero)(?: mais)? "
    r"(?:(?:para |pra )?(?:parcelar|negociar)|"
    r"(?:algum[ao]? |um |uma |nenhum[ao]? |essa |esse )?"
    r"(?:proposta|parcelamento|acordo|simula[cç][aã]o))"
    r"|s[oó] (?:quero|queria) (?:consultar|entender|saber (?:de|sobre)) "
    r"(?:(?:o|a) )?(?:(?:meu|minha|esse|essa) )?"
    r"(?:contrato|parcela|pend[eê]ncia|d[ií]vida)"
    r"|desisti|n[aã]o (?:vou|quero) fechar|(?:deixa|deixe) (?:pra|para) l[áa])"
)


def withdraws_quote(text: str) -> bool:
    text = text.strip(" .!?")
    if _QUOTE_WITHDRAWAL.fullmatch(text):
        return True
    clauses = re.fullmatch(r"(.+)[,.;] (.+)", text)
    return bool(
        clauses
        and _QUOTE_WITHDRAWAL.fullmatch(clauses[1])
        and (
            _QUOTE_WITHDRAWAL.fullmatch(clauses[2])
            or re.fullmatch(
                r"(?:quero|queria) consultar(?: (?:(?:o|a|meu|minha) )?"
                r"(?:contrato|parcela|pend[eê]ncia|d[ií]vida|saldo|vencimento))?",
                clauses[2],
            )
        )
    )


def usedigi_cash_choice(state: dict, method: str, text: str) -> bool:
    """Keep an existing cash quote, but never let a tool argument pick the first method."""
    text = " ".join(EMAIL_RE.sub("", text.casefold()).split()).rstrip(" ,.;!?")
    mentioned = set(re.findall(r"\b(?:pix|boleto)\b", text))
    if mentioned:
        if re.search(r"\b(?:aceitam?|aceitando|dispon[ií]vel|permitido)\b", text):
            return False
        preference = re.split(r"[,.;]|\bmas\b", text)[-1].strip()
        if chosen := cash_method_choice(preference.partition(" em vez de ")[0]):
            return chosen == method
        if re.search(r"\b(?:n[aã]o|sem (?:o )?(?:pix|boleto))\b", text):
            return False
        switch = re.search(
            r"\b(?:trocar?|mudar?) (?:o )?(?:pix|boleto) (?:por|para|pelo) (?:o )?(pix|boleto)\b",
            text,
        )
        return switch[1] == method if switch else mentioned == {method}
    pending = state.get("pending_payment_quote") or {}
    offer = pending.get("offer") or {}
    if not offer or offer.get("snapshot_id") != state.get("snapshot_id"):
        return False
    if negotiation_presentation.OTHER_PAYMENT_METHOD.search(text):
        return method != pending.get("method")
    return offer.get("payment_type") == "cash" and method == pending.get("method")


def usedigi_quote_block_reason(messages) -> str | None:
    history = iter(reversed(messages))
    for message in history:
        if message.type == "human":
            text = reply_text(message.content)
            if asks_to_close_quote(text):
                return "quote_closing_question"
            while (
                acceptance(text)
                or natural_quote_acceptance(text, scope_id=2)
                or asks_to_close_quote(text)
            ):
                previous = next(
                    (turn for turn in history if turn.type == "human"), None
                )
                text = reply_text(previous.content) if previous is not None else ""
            if withdraws_quote(text):
                return "quote_withdrawn_by_customer"
            break
        if message.type == "tool" and message.name == "generate_payment_offer":
            try:
                payload = json.loads(message.content)
            except (TypeError, ValueError):
                continue
            if (
                isinstance(payload, dict)
                and payload.get("reason") == "cash_method_required"
            ):
                return "cash_method_required"
        if (message.type == "tool" and message.name == "verify_and_get_customer") or (
            message.type == "ai"
            and any(
                call.get("name") == "verify_and_get_customer"
                for call in message.tool_calls
            )
        ):
            return "quote_during_identity_verification"
    return None


def fastcollect_web_demo(session: dict) -> bool:
    return session.get("portfolio_scope_id") == 5 and session.get("name_context") == {
        "provided": True,
        "source": "form",
    }


def free_text_consent_enabled(runtime, session: dict) -> bool:
    scope_id = session.get("portfolio_scope_id")
    return (scope_id == 2 or fastcollect_web_demo(session)) and portfolio_context(
        runtime
    ) == (scope_id, session.get("portfolio_tenant_id"))


def usedigi_registered_agreement(
    state: dict, customer_id: str | None, debt_id: str | None
) -> dict | None:
    if state.get("portfolio_scope_id") != 2:
        return None
    offer_dates = {
        offer.get("offer_id"): offer.get("created_at")
        for offer in state.get("offers", {}).values()
    }
    return min(
        (
            agreement
            for agreement in state.get("agreements", {}).values()
            if agreement.get("status") not in {"cancelled", "canceled"}
            and agreement.get("customer_id") in (None, customer_id)
            and agreement.get("debt_id") in (None, debt_id)
        ),
        key=lambda agreement: offer_dates.get(agreement.get("offer_id")) or "9999",
        default=None,
    )


def negotiation_revision(text: str) -> str:
    return re.sub(r"^(?:mudei de ideia|na verdade|pensando melhor)[, ]+", "", text)


def allows_contextual_discount(messages, saved: dict) -> bool:
    if not saved.get("reviewing_discount"):
        return False
    human = (msg for msg in reversed(messages) if msg.type == "human")
    next(human, None)
    acknowledgements = {"ok", "sim", "aceito", "entendi", "beleza", "tudo bem", "certo"}
    previous = next(
        (
            text
            for msg in human
            if (text := reply_text(msg.content).strip(" .!?")) not in acknowledgements
        ),
        "",
    )
    return not re.search(
        r"\b(?:dia|data|vence|vencimento|valor|reais|parcelas?)\b", previous
    )


def cash_discount_request(text: str, *, contextual: bool = False) -> dict | None:
    """Read a single explicit percentage from a request, never from model text."""
    request = re.fullmatch(
        r"(?:(?P<preface>se eu pagar [àa] vista)"
        r"(?: (?:no|via|por) (?P<preface_method>pix|boleto))?, )?"
        r"(?:(?:quero(?: pagar)?|posso(?: pagar)?|consigo|consegue|tenho|tem|pode simular"
        r"|e se (?:for|fosse|ficar)|e com|fechamos em|d[áa] (?:pra|para)(?: fazer)?) )?"
        r"(?:(?P<cash_prefix>[àa] vista)(?: com)? )?(?:desconto de )?"
        r"(?P<percent>[0-9]{1,3}(?:[,.][0-9]{1,2})?)(?: ?%| por cento)(?: de desconto)?"
        r"(?P<cash_suffix> [àa] vista)?"
        r"(?: (?:no|via|por) (?P<method>pix|boleto))?[.!?]?"
        r"(?: s[oó] quero consultar a condi[çc][ãa]o por enquanto[.!]?)?",
        negotiation_revision(text),
    )
    if not request:
        implied = contextual and re.fullmatch(
            r"e se (?:for|fosse|ficar) ([0-9]{1,3}(?:[,.][0-9]{1,2})?)[.!?]?",
            negotiation_revision(text),
        )
        if implied and Decimal(implied[1].replace(",", ".")) <= 100:
            return {
                "cash": False,
                "method": None,
                "percent": implied[1].replace(",", "."),
            }
        return None
    method = request["method"] or request["preface_method"]
    if request["preface_method"] and request["preface_method"] != method:
        return None
    return {
        "cash": bool(
            request["preface"] or request["cash_prefix"] or request["cash_suffix"]
        ),
        "method": method,
        "percent": request["percent"].replace(",", "."),
    }


def cash_method_choice(text: str) -> str | None:
    match = re.fullmatch(
        r"(?:(?:prefiro|quero|pode ser|(?:troca|trocar|muda|mude|mudar) (?:pra|para)) )?"
        r"(?:(?:o|no|via) )?(pix|boleto)(?:,? (?:por favor|pfv))?[.!?]?",
        negotiation_revision(text),
    )
    return match[1] if match else None


def cash_negotiation(session: dict) -> dict:
    """Get the selected cash terms only while their policy receipt is valid."""
    context = session.get("cash_negotiation")
    if (
        not isinstance(context, dict)
        or not fastcollect_web_demo(session)
        or not session.get("fastcollect_principal_demo")
        or not session.get("identity_verified")
        or session.get("unbound_session")
        or session.get("agreements")
        or context.get("method") not in {"pix", "boleto"}
        or not isinstance(context.get("receipt"), dict)
        or context["receipt"].get("snapshot_id") != session.get("snapshot_id")
        or context["receipt"]
        != session.get("receipts", {}).get(context.get("policy_path"))
    ):
        return {}
    return context


def remember_cash_negotiation(
    session: dict, path: str, method: str, *, reviewing: bool
):
    receipt = session.get("receipts", {}).get(path)
    if receipt and session.get("fastcollect_principal_demo"):
        session["cash_negotiation"] = {
            "method": method,
            "policy_path": path,
            "receipt": receipt,
            "reviewing_discount": reviewing,
        }


def clear_cash_negotiation(session: dict) -> None:
    if session.pop("cash_negotiation", None):
        pending = session.get("pending_payment_quote") or {}
        if pending.get("offer", {}).get("payment_type") == "cash":
            session.pop("pending_payment_quote", None)


def cash_discount_inquiry(text: str) -> re.Match | None:
    return re.fullmatch(
        r"(?:(?:se eu (?:pagar|quitar) )?[àa] vista,? )?"
        r"(?:(?:eu )?(?:quero|consigo|tenho|tem|d[áa] (?:para|pra) conseguir|qual [ée] o) )?"
        r"(?:(?:um|algum) )?desconto(?: [àa] vista)?"
        r"(?: (?:no|via|por) (?P<method>pix|boleto))?",
        text.rstrip(" .!?"),
    )


def cash_quote_method(pending, metadata) -> str | None:
    if not pending:
        return None
    offer = pending["offer"]
    if offer["payment_type"] == "cash" and offer["offer_id"] == metadata.get(
        "payment_quote_id"
    ):
        return pending["method"]
    return None


def demo_cash_discount_authorized(
    runtime, session, percent: Decimal, method: str
) -> bool:
    """A model may only forward a requested percentage or replay an accepted quote."""
    messages = runtime.state.get("messages", [])
    history = iter(reversed(messages))
    human = next((message for message in history if message.type == "human"), None)
    if human is None:
        return False
    previous = next((message for message in history if message.type == "ai"), None)
    context = previous.additional_kwargs if previous is not None else {}
    text = reply_text(human.content)
    pending = session.get("pending_payment_quote")
    saved = cash_negotiation(session)
    cash = context.get("payment_modality", {}).get("payment_type") == "cash"
    prior_method = (
        context.get("cash_discount_method")
        or cash_quote_method(pending, context)
        or saved.get("method")
    )
    if request := cash_discount_request(
        text, contextual=allows_contextual_discount(messages, saved)
    ):
        if cash or request["cash"] or prior_method:
            return Decimal(request["percent"]) == percent and (
                request["method"] or prior_method
            ) in (
                None,
                method,
            )
    requested = context.get("cash_requested_discount")
    if requested is not None and cash and cash_method_choice(text) == method:
        return Decimal(requested) == percent
    if (
        not pending
        or pending["method"] != method
        or pending.get("requested_discount") is None
    ):
        return False
    return Decimal(pending["requested_discount"]) == percent and confirmed_quote(
        messages,
        human.id,
        pending,
        natural=True,
        scope_id=5,
        context=runtime.context,
        free_text=free_text_consent_enabled(runtime, session),
    )


def entry_demo_acceptance(text: str) -> bool:
    return bool(
        re.fullmatch(
            r"sim(?:,? (?:consigo|pode seguir|quero))?|pode seguir|aceito",
            text.rstrip(".!"),
        )
    )


def direct_demo_consent(messages, offer: dict, method: str, discount) -> bool:
    choices = []
    preceding = None
    for message in reversed(messages):
        if message.type == "ai" and not message.tool_calls:
            meta = message.additional_kwargs
            if meta.get("payment_quote_id") and len(choices) <= 1:
                return False
            if meta.get("payment_quote_id") or meta.get("payment_agreement_created"):
                break
            if preceding is None:
                preceding = meta
        if message.type == "human":
            choices.append(reply_text(message.content).rstrip(".!"))
    if not choices or any(
        re.search(
            r"\b(?:simul\w*|s[oó] (?:consultar|ver|comparar)|quanto (?:fica|ficaria))\b",
            choice,
        )
        for choice in choices
    ):
        return False
    latest = choices[0]
    if offer["payment_type"] == "cash":
        return bool(
            re.fullmatch(
                rf"(?:(?:prefiro|quero|pode ser) (?:no |via )?)?{method}(?:,? por favor)?",
                latest,
            )
            and len(choices) > 1
            and re.fullmatch(
                r"(?:(?:quero pagar|vou pagar|prefiro|pagar|pagamento) )?[àa] vista",
                choices[1],
            )
            or re.fullmatch(
                rf"(?:quero|vou) pagar [àa] vista (?:no |via |com |por )?{method}",
                latest,
            )
        )
    entry_terms = (preceding or {}).get("fastcollect_entry_terms")
    return entry_terms == {
        "minimum_down_payment_amount": offer.get("down_payment_amount"),
        "installments": offer["installments"],
        "method": method,
        "policy_path": offer["policy_source"]["path"],
        "requested_discount": discount,
    } and entry_demo_acceptance(latest)


# Match a refusal of negotiation itself. Declining Pix or a specific offer
# still leaves the customer's request for another option or information open.
NO_MORE_OFFERS = re.compile(
    r"\b(?:eu )?(?:nao (?:quero|desejo|preciso de) (?:mais )?(?:negociar|"
    r"continuar (?:a |esta |essa )?negociacao|alternativas|contrapropostas?|ofertas|propostas|condicoes|opcoes|"
    r"(?:outr[ao]s?|nov[ao]s?|nenhuma?) (?:condic(?:ao|oes)|propostas?|ofertas?|opcoes|opcao|alternativas?))"
    r"|(?:pode|quero|prefiro) (?:encerrar|parar) (?:a |esta |essa )?negociacao)"
    r"(?: (?:por enquanto|por hoje|agora|hoje))?(?:,? (?:por favor|obrigad[oa]))?(?=[.!;,]|$)"
)


# A policy explanation can be followed by a sales invitation even without a question mark.
_INVITATION = re.compile(
    r"(?<!n[ãa]o )\b(?:(?:caso|se) (?:tenha interesse|queira|quiser|desej[ae]r?|preferir)|"
    r"(?:permane[çc]o|fico|estou) [àa] disposi[çc][ãa]o|"
    r"(?:podemos|posso|que tal|gostaria de|voc[êe] (?:quer|prefere|gostaria)) "
    r"(?:lhe |te )?(?:oferecer|seguir|avaliar|simular|consultar|verificar|prosseguir|negociar|apresentar)|"
    r"(?:como|deseja|quer) (?:deseja |prefere )?(?:seguir|prosseguir|continuar)|"
    r"(?:uma |outra )?alternativa (?:seria|[ée])|(?:tamb[ée]m |ainda )?posso oferecer)\b",
    re.IGNORECASE,
)


def without_sales_invitation(text: str) -> str:
    sentences = re.split(r"(?<=[.!?])(?=\s)|(?=\n\n)", text)
    kept = []
    for sentence in sentences:
        match = _INVITATION.search(sentence)
        if match is None:
            kept.append(sentence)
            continue
        before = sentence[: match.start()].rstrip(" ,;:")
        before = re.sub(
            r"[,;:]? (?:mas|por[ée]m|ent[ãa]o)$", "", before, flags=re.I
        ).rstrip()
        if before.strip() and not before.lstrip().casefold().startswith("como voc"):
            kept.append(before + ".")
    return "".join(kept).strip() or "Entendido. Vamos encerrar a negociação por aqui."


def acceptance(text):
    return re.fullmatch(
        r"(?:sim[, ]+)?(?:confirmo|aceito)(?P<subject> (?:o|este|esse) acordo| (?:a|esta|essa) proposta)?[.!]?",
        text,
    )


def natural_quote_acceptance(text: str, *, scope_id: int | None = None) -> bool:
    if scope_id == 2 and re.fullmatch(
        r"(?:sim[,.]? )?(?:"
        r"(?:eu )?(?:aceito|confirmo(?: que aceito)?|concordo|autorizo|aprovo)"
        r"|(?:(?:est[aá]|t[aá]) )?(?:confirmad[oa]|fechado|combinado)"
        r"|(?:(?:estou|t[oô]) )?de acordo|fechou"
        r"|(?:pode|podemos|quero|vamos) (?:fechar|confirmar|concluir|seguir|prosseguir))"
        r"(?: (?:(?:com )?(?:(?:a|esta|essa) proposta|(?:o|este|esse) acordo"
        r"|(?:os|estes|esses) termos|(?:as|estas|essas) condi[cç][oõ]es)"
        r"|(?:nestas|nessas) condi[cç][oõ]es))?(?:,? por favor)?[.!]*",
        text,
    ):
        return True
    return bool(
        re.fullmatch(
            r"(?:sim(?:,? (?:quero(?: seguir)?|pode (?:seguir|prosseguir)))?"
            r"|pode (?:seguir|prosseguir)|quero seguir|vamos seguir)(?:,? por favor)?[.!]?",
            text,
        )
    )


def asks_to_close_quote(text: str) -> bool:
    if not text.endswith("?"):
        return False
    question = re.sub(
        r"^(?:d[áa] (?:para|pra)|posso|poderia|consegue) ",
        "podemos ",
        re.sub(r"^ser[áa] que ", "", text.rstrip(" ?")).removesuffix(" assim"),
    )
    return bool(
        re.search(r"\b(?:fechar|confirmar|concluir|seguir|prosseguir)\b", question)
        and natural_quote_acceptance(question, scope_id=2)
    )


# A new subject, payment method or number must return to the normal conversation.
_CONTINUATION_WORDS = frozenset(
    """a agora ainda as assim com como da de desse dessa desses dessas do e ele ela
    em entao essa esse essas esses esta este eu isso isto me minha minhas mesmo mesma
    mesmos mesmas meu na nessa nesse nessas nesses no o os ou outra outras outro outros
    para por pra qual quais que se sem so um uma voce
    aceito acordo alternativa alternativas certo condicao condicoes confirmo continua
    continuar continue consigo consegue dar dizendo entendi fazer fecha fechar fica forma
    frente ha ir jeito negociacao ok opcao opcoes passo pode podemos poderia posso
    precisa preciso propoe proposta prosseguir proximo proximos quero
    resolvemos resolver resolvo segue seguimos seguir seria sim solucoes solucao sao tem
    temos termos tudo vai vamos""".split()
)


def resumes_refusal(text: str) -> bool:
    """A short reply made only of references to the refused proposal adds no new terms."""
    words = re.findall(r"[^\W_]+", text)
    return bool(words) and _CONTINUATION_WORDS.issuperset(words)


def installment_limit_reply(limit) -> str | None:
    if type(limit) is int and 2 <= limit <= 360:
        return f"Para este contrato, o limite é de {limit} pagamentos no total."
    if not isinstance(limit, dict):
        return None
    total = limit.get("max_payments")
    entry = limit.get("entry_required")
    if type(total) is not int or not 1 <= total <= 360 or type(entry) is not bool:
        return None
    unit = "pagamento" if total == 1 else "pagamentos"
    text = f"Para este contrato, o limite é de {total} {unit} no total."
    if entry and total > 1:
        remaining = total - 1
        unit = "parcela" if remaining == 1 else "parcelas"
        return (
            f"{text} A entrada é o primeiro pagamento, seguida de {remaining} {unit}."
        )
    return f"{text} Se houver entrada, ela conta como um dos pagamentos."


def standalone_email(text: str) -> str:
    return text if 3 <= len(text) <= 254 and EMAIL_RE.fullmatch(text) else ""


def _email_before_reminder(shown, supplied, offer_id: str) -> str:
    if (
        shown is not None
        and shown.type == "ai"
        and shown.content == QUOTE_EMAIL_CONFIRMATION
        and shown.additional_kwargs.get("payment_quote_id") == offer_id
        and supplied is not None
        and supplied.type == "human"
    ):
        return standalone_email(reply_text(supplied.content))
    return ""


def early_quote_email(messages, offer_id: str) -> str:
    history = iter(reversed(messages))
    next((message for message in history if message.type == "human"), None)
    shown = next(history, None)
    while shown and shown.type == "ai" and shown.additional_kwargs.get(
        "payment_quote_confirmation_request"
    ):
        if (
            shown.content != QUOTE_EMAIL_CONFIRMATION
            or shown.additional_kwargs.get("payment_quote_id") != offer_id
        ):
            return ""
        answer = next(history, None)
        if answer is None or answer.type != "human":
            return ""
        shown = next(history, None)
    return _email_before_reminder(shown, next(history, None), offer_id)


def reply_to_current_quote(
    messages,
    message_id,
    pending,
    *,
    natural: bool = False,
    scope_id: int | None = None,
    context: dict | None = None,
) -> str:
    """Return the user's text only when replying to the current displayed terms."""
    if not pending or not message_id:
        return ""
    history = iter(reversed(messages))
    latest = next((m for m in history if m.type == "human"), None)
    shown = next(history, None)
    if latest is None or latest.id != message_id or shown is None or shown.type != "ai":
        return ""
    offer = pending["offer"]
    while scope_id == 2:
        if shown.additional_kwargs.get("payment_quote_clarification"):
            question = next(history, None)
            if (
                shown.additional_kwargs.get("payment_quote_id") != offer["offer_id"]
                or question is None
                or question.type != "human"
                or not asks_to_close_quote(reply_text(question.content))
            ):
                return ""
        elif shown.additional_kwargs.get("payment_quote_confirmation_request"):
            answer = next(history, None)
            if (
                shown.additional_kwargs.get("payment_quote_id") != offer["offer_id"]
                or answer is None
                or answer.type != "human"
            ):
                return ""
        elif shown.content == QUOTE_EMAIL_CONFIRMATION:
            if not _email_before_reminder(
                shown, next(history, None), offer["offer_id"]
            ):
                return ""
        else:
            break
        shown = next(history, None)
        if shown is None or shown.type != "ai":
            return ""
    source_id = offer.get("source_message_id")
    if not source_id or source_id == message_id:
        return ""
    standard = preview(offer, pending["method"])
    configured = preview(offer, pending["method"], natural=natural, scope_id=scope_id)
    style = shown.additional_kwargs.get("negotiation_style")
    if natural and isinstance(style, str) and style in negotiation_presentation.STYLES:
        configured = negotiation_presentation.render(configured, style, stage="quote")
    custom = workflow_payment_preview(
        offer, pending["method"], context, scope_id=scope_id
    )
    if (
        shown.additional_kwargs.get("payment_quote_id") == offer["offer_id"]
        and (
            shown.content == standard
            or ((natural or scope_id == 2) and shown.content == configured)
            or (custom is not None and shown.content == custom)
            or (
                scope_id == 2
                and custom is not None
                and shown.content
                == workflow_installment_preview(offer, pending["method"], context)
            )
        )
        and next((m.id for m in history if m.type == "human"), None) == source_id
    ):
        return reply_text(latest.content)
    return ""


def acceptance_evidence(pending: dict, message_id: str, text: str) -> dict:
    return {
        "offer_id": pending["offer"]["offer_id"],
        "message_id": message_id,
        "answer_sha256": sha256(text.encode("utf-8")).hexdigest(),
    }


def confirmed_quote(
    messages,
    message_id,
    pending,
    *,
    natural: bool = False,
    scope_id: int | None = None,
    context: dict | None = None,
    free_text: bool = False,
) -> bool:
    text = reply_to_current_quote(
        messages,
        message_id,
        pending,
        natural=natural,
        scope_id=scope_id,
        context=context,
    )
    return bool(
        text
        and (
            acceptance(text)
            or (
                (natural or scope_id == 2)
                and natural_quote_acceptance(text, scope_id=scope_id)
            )
            or (
                free_text
                and pending.get("acceptance_evidence")
                == acceptance_evidence(pending, message_id, text)
            )
        )
    )
