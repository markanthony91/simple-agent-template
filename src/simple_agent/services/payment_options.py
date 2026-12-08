"""Read-only negotiation options from the canonical policy pinned to a session."""

from simple_agent.services.customer_knowledge import customer_knowledge
from simple_agent.services.offer_policy import (
    DownPaymentRequired,
    InstallmentAmountBelowMinimum,
    debt_days_overdue,
    money,
    overdue_tier,
    policy_document_scope,
    read_policy_document,
    resolve_offer_discount,
    terms_for_payment_type,
    validate_and_price_policy,
)
from simple_agent.services.payment_policy import validate_requested_payment_policy

METHOD_LABELS = {"pix": "Pix", "boleto": "boleto"}
INSTALLMENT_DATE_REPLY = (
    "A simulação não permite confirmar a data de vencimento que você pediu. "
    "Para consultar os valores, escreva «só os valores». "
    "Para negociar com o vencimento padrão, escreva «aceito o vencimento padrão»."
)


def _validate_option(session, path, payment_type, count, method):
    try:
        validate_requested_payment_policy(session, path, payment_type, count, method)
    except DownPaymentRequired as entry:
        validate_requested_payment_policy(
            session, path, payment_type, count, method, entry.minimum
        )


def payment_options(session, payment_type):
    """Resolve a modality, falling back to validated cash if UseDigi forbids installments."""
    from simple_agent.tools.okf_tools import scoped_service

    snapshot = session.get("snapshot_id")
    scope = session.get("portfolio_scope_id")
    if (
        type(scope) is not int
        or scope <= 0
        or not isinstance(snapshot, str)
        or not snapshot.startswith(f"portfolio-{scope}-")
    ):
        return None
    try:
        directory = customer_knowledge(session).get("okf_directory")
        service, roots = scoped_service(session)
        if not directory or not any(
            root != "GLOBAL" and (directory == root or directory.startswith(root + "/"))
            for root in roots or ()
        ):
            return None
        with policy_document_scope():
            candidates = []
            fixture = session["fixture"]
            if money(fixture["debt"]["current_amount"]) <= 0:
                return None
            for file in (service.root / directory).rglob("*.md"):
                if file.name in service.RESERVED_MARKDOWN:
                    continue
                path = service.canonical_path(file.relative_to(service.root).as_posix())
                if not path.startswith(directory + "/"):
                    return None
                _, digest, meta = read_policy_document(snapshot, path)
                if (
                    meta.get("type") == "Policy"
                    and meta.get("institution") == fixture["institution"]
                    and meta.get("product") == fixture["product"]
                    and meta.get("policy_role") != "auxiliary"
                    and ("negotiation" in meta or "payment" in meta)
                ):
                    candidates.append((path, digest, meta))
            if len(candidates) != 1:
                return None
            path, digest, meta = candidates[0]
            if meta.get("policy_role") != "canonical":
                return None
            negotiation = meta["negotiation"]
            if (
                scope == 2
                and payment_type == "installment"
                and isinstance(negotiation, dict)
                and negotiation.get("payment_types") == ["cash"]
            ):
                payment_type = "cash"
            policy = terms_for_payment_type(negotiation, payment_type)
            methods = meta["payment"]["methods_by_payment_type"][payment_type]
            if (
                not isinstance(methods, list)
                or not methods
                or len(set(methods)) != len(methods)
                or not all(method in METHOD_LABELS for method in methods)
            ):
                return None
            count = 1
            if payment_type == "installment":
                # The alternate legacy overdue rule continues through the normal flow.
                if "installment_overdue_rule" in policy:
                    return None
                limit = policy
                if "installment_tiers" in policy:
                    limit = overdue_tier(
                        policy["installment_tiers"], debt_days_overdue(fixture)
                    )
                count = limit["max_installments"]
                if type(count) is not int or not 2 <= count <= 360:
                    return None
            receipt = {"hash": digest, "snapshot_id": snapshot}
            scoped = {**session, "receipts": {path: receipt}}
            for method in methods:
                try:
                    _validate_option(scoped, path, payment_type, count, method)
                except InstallmentAmountBelowMinimum as error:
                    if scope != 2 or not 2 <= error.max_payments < count:
                        return None
                    count = error.max_payments
                    _validate_option(scoped, path, payment_type, count, method)
            return {
                "payment_type": payment_type,
                "policy_path": path,
                "receipt": receipt,
                "methods": methods,
                "installments": count,
            }
    except (ArithmeticError, KeyError, OSError, TypeError, ValueError):
        return None


def modality_reply(options, *, ask_for_count=True):
    methods = " ou ".join(METHOD_LABELS[method] for method in options["methods"])
    if options["payment_type"] == "cash":
        if len(options["methods"]) == 1:
            return f"O pagamento à vista é via {methods}. Quer simular por esse meio?"
        return f"Para pagar à vista, você prefere {methods}?"
    reply = (
        f"O parcelamento é via {methods}, em até {options['installments']} pagamentos."
    )
    return reply + (" Em quantos pagamentos você quer seguir?" if ask_for_count else "")


def cash_discount_reply(session, options, method, *, refused_percentage=None):
    from simple_agent.services.payment_quote import brl

    receipt = options["receipt"]
    path = options["policy_path"]
    scoped = {**session, "receipts": {path: receipt}}
    label = f"à vista via {METHOD_LABELS[method]}" if method else "à vista"
    try:
        with policy_document_scope():
            _, _, meta = read_policy_document(receipt["snapshot_id"], path)
            terms = terms_for_payment_type(meta["negotiation"], "cash")
            tiers = terms.get("max_discount_tiers")
            if tiers is None:
                percent = resolve_offer_discount(terms, session["fixture"])
            else:
                tier = overdue_tier(tiers, debt_days_overdue(session["fixture"]))
                percent = money(tier["max_discount_percentage"])
            if refused_percentage is not None and (
                tiers is None or money(refused_percentage) <= percent
            ):
                return None
            if not percent and refused_percentage is None:
                return f"A política desta dívida prevê pagamento {label} sem desconto."
            _, total = validate_and_price_policy(scoped, path, "cash", 1, percent)
    except (ArithmeticError, KeyError, OSError, TypeError, ValueError):
        if refused_percentage is not None:
            return None
        return (
            f"Não consegui confirmar uma condição de desconto {label} para esta dívida."
        )
    rate = format(percent.normalize(), "f").replace(".", ",")
    if refused_percentage is not None:
        requested = format(money(refused_percentage).normalize(), "f").replace(".", ",")
        payment = "o Pix" if method == "pix" else "o boleto"
        return (
            f"Para {payment} à vista, o limite de desconto é de {rate}%. "
            f"Os {requested}% que você pediu ficam acima desse limite."
        )
    if tiers is not None:
        return f"Para pagamento {label}, a política permite até {rate}% de desconto nesta dívida."
    return f"Pela política, o pagamento {label} tem {rate}% de desconto e fica em {brl(total)}."


def installment_previews(session, options, counts, method):
    """Price alternatives on a copy without selecting or persisting any offer."""
    from simple_agent.tools.collection_tools import _generate_offer

    path = options["policy_path"]
    offers = []
    with policy_document_scope():
        for count in sorted(set(counts)):
            if not 2 <= count <= options["installments"]:
                continue
            state = {**session, "offers": {}}
            down_payment = "0"
            try:
                try:
                    canonical, discount, _ = validate_requested_payment_policy(
                        state, path, "installment", count, method
                    )
                except DownPaymentRequired as entry:
                    down_payment = entry.minimum
                    canonical, discount, _ = validate_requested_payment_policy(
                        state, path, "installment", count, method, down_payment
                    )
            except (ValueError, ArithmeticError):
                continue
            offer = _generate_offer(
                state, "installment", count, discount, canonical, ("", ""), down_payment
            )
            if offer["available"]:
                offers.append(offer)
    return offers
