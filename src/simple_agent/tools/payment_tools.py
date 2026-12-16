from __future__ import annotations

from simple_agent.tool_timing import timed_tool

import json
import hashlib
import re
import sqlite3
import psycopg
from calendar import monthrange
from datetime import date, datetime, timezone
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from typing import Literal
from uuid import NAMESPACE_URL, uuid4, uuid5
from zoneinfo import ZoneInfo

from langchain.tools import ToolRuntime
from langchain_core.tools import tool

from simple_agent.services.channel_console import ChannelConsoleError, request_json
from simple_agent.services.offer_policy import (
    CanonicalPolicyRequired,
    DownPaymentRequired,
    InstallmentAmountBelowMinimum,
    InstallmentLimitExceeded,
    money,
    policy_document_scope,
)
from simple_agent.services.payment_quote import (
    EMAIL_RE,
    confirmed_quote,
    demo_cash_discount_authorized,
    direct_demo_consent,
    fastcollect_web_demo,
    free_text_consent_enabled,
    remember_cash_negotiation,
    usedigi_cash_choice,
    usedigi_quote_block_reason,
    usedigi_registered_agreement,
)
from simple_agent.services.payment_policy import (
    validate_requested_payment_policy,
    validate_payment_policy,
)
from simple_agent.services.session_store import (
    SessionStore,
    latest_user_message,
    portfolio_context,
    thread_id,
)
from simple_agent.tools.collection_tools import _create_agreement, _generate_offer


class _CompositeError(Exception):
    pass


def _json(payload: dict) -> str:
    return json.dumps(payload, ensure_ascii=False)


def _public(payload: dict) -> dict:
    return {key: value for key, value in payload.items() if key != "idempotency_key"}


def _agreement(state: dict, agreement_id: str) -> dict | None:
    return next(
        (
            agreement
            for agreement in state.get("agreements", {}).values()
            if agreement.get("agreement_id") == agreement_id
        ),
        None,
    )


def _usedigi_agreement_reply(state: dict, agreement: dict) -> dict:
    offer = next(
        (
            item
            for item in state["offers"].values()
            if item["offer_id"] == agreement.get("offer_id")
        ),
        None,
    )
    payment = next(
        (
            item
            for item in state["payments"].values()
            if item["agreement_id"] == agreement.get("agreement_id")
            and item["installment_number"] == 1
        ),
        None,
    )
    return {
        "created": False,
        "reason": "agreement_already_registered",
        "agreement": agreement,
        "offer": offer,
        "payment": _public(payment) if payment else None,
        "summary_sent": bool(
            payment
            and any(
                delivery.get("payment_id") == payment["payment_id"] and delivery.get("sent")
                for delivery in state["deliveries"].values()
            )
        ),
    }


def _create_payment(
    state: dict, agreement: dict, method: str, installment_number: int
) -> dict:
    if agreement.get("status") == "settled":
        return {"created": False, "reason": "agreement_already_settled"}
    if type(installment_number) is not int or not 1 <= installment_number <= len(
        agreement["installment_schedule"]
    ):
        return {"created": False, "reason": "invalid_installment_number"}
    try:
        evidence = validate_payment_policy(state, agreement, method)
    except (ValueError, ArithmeticError) as exc:
        return {"created": False, "reason": str(exc)}
    key = f"{agreement['agreement_id']}:{method}:{installment_number}"
    previous = next(
        (item for item in state["payments"].values() if item["idempotency_key"] == key),
        None,
    )
    if previous:
        return _public(previous)
    payment_id = f"PAY-{uuid4().hex}"
    payment = {
        "created": True,
        "payment_id": payment_id,
        "agreement_id": agreement["agreement_id"],
        "method": method,
        "installment_number": installment_number,
        "amount": agreement["installment_schedule"][installment_number - 1],
        "status": "pending",
        "is_simulation": True,
        "payment_code": f"DUMMY-{method.upper()}-{uuid4().hex.upper()}",
        "created_at": datetime.now(timezone.utc).isoformat(),
        "policy_source": evidence,
        "idempotency_key": key,
    }
    state["payments"][payment_id] = payment
    if agreement.get("down_payment_amount") and installment_number == 1:
        payment["is_down_payment"] = True
    agreement["status"] = "payment_pending"
    return _public(payment)


@tool
@timed_tool
def generate_payment_offer(
    payment_type: Literal["cash", "installment"],
    method: Literal["pix", "boleto"],
    policy_path: str,
    runtime: ToolRuntime,
    installments: int | None = None,
    down_payment_amount: str = "0",
    discount_percentage: str | None = None,
) -> str:
    """Simulate the policy-approved terms and show the exact quote to the customer.

    Use this tool for personal quotes and installment simulations, including when
    the user only wants to compare prices. Never calculate a quote in the model.
    Use the canonical policy_path from okf_read; omit a discount unless requested
    within the published tier and basis. Pass the chosen method and installment
    count (including any entry). Ask for missing terms rather than guessing.
    If down_payment_required, ask the customer what entry they want to pay.
    If canonical_policy_required, read the returned canonical path and retry.
    A simulation returns simulated=true and cannot issue a payment code. Only
    after the customer explicitly confirms the displayed quote, call again with
    the same terms. Only created=true confirms an agreement and dummy payment.
    agreement_already_registered returns the existing agreement and payment.
    """
    invalid = None
    if payment_type == "installment" and installments is None:
        invalid = {
            "created": False,
            "reason": "offer_terms_missing",
            "missing_fields": ["installments"],
        }
    installments = 1 if installments is None else installments
    if (
        type(installments) is not int
        or installments < 1
        or (payment_type == "cash" and installments != 1)
    ):
        invalid = {"created": False, "reason": "invalid_payment_terms"}
    try:
        with (
            policy_document_scope(),
            SessionStore().transaction(
                thread_id(runtime), persist_payments=True
            ) as state,
        ):
            if state.get("portfolio_scope_id") == 2 and state.get("identity_verified"):
                fixture = state["fixture"]
                agreement = usedigi_registered_agreement(
                    state,
                    fixture.get("customer_id"),
                    fixture.get("debt", {}).get("debt_id"),
                )
                if agreement:
                    scope = portfolio_context(runtime)
                    if state.get("unbound_session") or (
                        scope and scope != (2, state.get("portfolio_tenant_id"))
                    ):
                        return _json(
                            {"created": False, "reason": "payment_session_mismatch"}
                        )
                    return _json(_usedigi_agreement_reply(state, agreement))
            if invalid:
                return _json(invalid)
            if state.get("portfolio_scope_id") == 2 and (
                blocked := usedigi_quote_block_reason(runtime.state.get("messages", []))
            ):
                return _json({"created": False, "reason": blocked})
            if not state.get("identity_verified"):
                return _json(
                    {"created": False, "reason": "identity_verification_required"}
                )
            fastcollect_demo = fastcollect_web_demo(state)
            if payment_type == "installment" and state.get(
                "installment_due_date_pending"
            ):
                return _json(
                    {"created": False, "reason": "installment_due_date_unresolved"}
                )
            requested_discount = discount_percentage
            try:
                if (
                    fastcollect_demo
                    and state.get("fastcollect_principal_demo")
                    and payment_type == "cash"
                    and discount_percentage is not None
                    and (percent := money(discount_percentage))
                    and not demo_cash_discount_authorized(
                        runtime,
                        state,
                        percent,
                        method,
                    )
                ):
                    raise ValueError("discount_request_required")
                policy_path, discount_percentage, sole_method = (
                    validate_requested_payment_policy(
                        state,
                        policy_path,
                        payment_type,
                        installments,
                        method,
                        down_payment_amount,
                        discount_percentage,
                    )
                )
            except DownPaymentRequired as exc:
                result = {
                    "created": False,
                    "reason": "down_payment_required",
                    "minimum_down_payment_amount": exc.minimum,
                }
                if fastcollect_demo:
                    try:
                        canonical, _, _ = validate_requested_payment_policy(
                            state,
                            policy_path,
                            payment_type,
                            installments,
                            method,
                            exc.minimum,
                            requested_discount,
                        )
                    except (KeyError, ValueError, ArithmeticError) as invalid:
                        reason = (
                            "policy_terms_undefined"
                            if isinstance(invalid, KeyError)
                            else str(invalid)
                        )
                        return _json({"created": False, "reason": reason})
                    result["fastcollect_entry_terms"] = {
                        "minimum_down_payment_amount": exc.minimum,
                        "installments": installments,
                        "method": method,
                        "policy_path": canonical,
                        "requested_discount": requested_discount,
                    }
                return _json(result)
            except CanonicalPolicyRequired as exc:
                return _json(
                    {
                        "created": False,
                        "reason": "canonical_policy_required",
                        "canonical_policy_path": exc.path,
                    }
                )
            except InstallmentLimitExceeded as exc:
                refusal = {"created": False, "reason": str(exc)}
                if state.get("portfolio_scope_id") == 5:
                    refusal["installment_limit"] = exc.limit
                return _json(refusal)
            except InstallmentAmountBelowMinimum as exc:
                refusal = {"created": False, "reason": str(exc)}
                if state.get("portfolio_scope_id") == 2 and exc.max_payments >= 2:
                    refusal["effective_installment_limit"] = exc.max_payments
                return _json(refusal)
            except (KeyError, ValueError, ArithmeticError) as exc:
                reason = (
                    "policy_terms_undefined" if isinstance(exc, KeyError) else str(exc)
                )
                return _json({"created": False, "reason": reason})
            source_message = latest_user_message(runtime)
            message_id, user_text = source_message
            if (
                state.get("portfolio_scope_id") == 2
                and payment_type == "cash"
                and not sole_method
                and str(state.get("snapshot_id", "")).startswith("portfolio-2-")
                and not usedigi_cash_choice(state, method, user_text)
            ):
                return _json({"created": False, "reason": "cash_method_required"})
            offer = _generate_offer(
                {**state, "offers": {}},
                payment_type,
                installments,
                discount_percentage,
                policy_path,
                source_message,
                down_payment_amount,
            )
            if not offer.get("available"):
                return _json(
                    {"created": False, "reason": offer.get("reason"), "offer": offer}
                )
            candidate = {**offer, "agreement_id": "pending", "status": "created"}
            try:
                validate_payment_policy(state, candidate, method)
            except (ValueError, ArithmeticError) as exc:
                raise _CompositeError(str(exc)) from exc
            pending = state.get("pending_payment_quote")
            matches = False
            if pending and pending["method"] == method:
                previous = pending["offer"]
                matches = all(
                    previous.get(k) == offer.get(k)
                    for k in (
                        "customer_id",
                        "debt_id",
                        "payment_type",
                        "debt_amount",
                        "negotiated_amount",
                        "discount_amount",
                        "discount_percentage",
                        "installments",
                        "installment_schedule",
                        "down_payment_amount",
                        "policy_source",
                        "snapshot_id",
                    )
                )
            accepted = matches and confirmed_quote(
                runtime.state.get("messages", []),
                message_id,
                pending,
                natural=fastcollect_demo,
                scope_id=state.get("portfolio_scope_id"),
                context=runtime.context,
                free_text=free_text_consent_enabled(runtime, state),
            )
            direct = (
                fastcollect_demo
                and bool(message_id)
                and direct_demo_consent(
                    runtime.state.get("messages", []), offer, method, requested_discount
                )
            )
            if fastcollect_demo and message_id:
                completed = next(
                    (
                        agreement
                        for agreement in state["agreements"].values()
                        if agreement.get("authorization_message_id") == message_id
                    ),
                    None,
                )
                if completed and (
                    not matches or previous["offer_id"] != completed["offer_id"]
                ):
                    raise _CompositeError("offer_terms_changed")
            if matches:
                existing = state["agreements"].get(previous["offer_id"])
                fresh = datetime.now(timezone.utc) < datetime.fromisoformat(
                    previous["expires_at"]
                )
                if (
                    existing
                    and existing.get("authorization_message_id") == message_id
                    and (accepted or direct)
                ):
                    offer = previous
                elif (
                    fresh
                    and not existing
                    and (accepted or previous["source_message_id"] == message_id)
                ):
                    offer = previous
                else:
                    accepted = False
            if direct or not accepted:
                state["pending_payment_quote"] = {
                    "method": method,
                    "offer": offer,
                    "requested_discount": requested_discount,
                }
            if not accepted and not direct:
                if fastcollect_demo and payment_type == "cash":
                    remember_cash_negotiation(
                        state,
                        policy_path,
                        method,
                        reviewing=requested_discount is not None,
                    )
                elif payment_type != "cash":
                    state.pop("cash_negotiation", None)
                return _json(
                    {
                        "created": False,
                        "simulated": True,
                        "method": method,
                        "offer": offer,
                    }
                )
            state["offers"][offer["offer_id"]] = offer
            agreement = _create_agreement(
                state,
                offer["offer_id"],
                message_id,
                "customer_requested_terms" if direct else "explicit_confirmation",
            )
            if not agreement.get("created"):
                raise _CompositeError(agreement.get("reason"))
            payment = _create_payment(state, agreement, method, 1)
            if not payment.get("created"):
                raise _CompositeError(payment.get("reason"))
            state.pop("cash_negotiation", None)
            return _json(
                {
                    "created": True,
                    "offer": offer,
                    "agreement": agreement,
                    "payment": payment,
                }
            )
    except _CompositeError as exc:
        return _json({"created": False, "reason": str(exc)})


@tool
@timed_tool
def create_payment_instruction(
    agreement_id: str,
    method: Literal["pix", "boleto"],
    runtime: ToolRuntime,
    installment_number: int = 1,
) -> str:
    """Create an unmistakably invalid dummy PIX or boleto for a simulated agreement.

    The backend revalidates the pinned OKF policy. Only created=true authorizes
    presenting the returned dummy code; it can never be used for a real payment.
    """
    with SessionStore().transaction(thread_id(runtime), persist_payments=True) as state:
        if not state.get("identity_verified"):
            return _json({"created": False, "reason": "identity_verification_required"})
        agreement = _agreement(state, agreement_id)
        if not agreement:
            return _json({"created": False, "reason": "valid_agreement_required"})
        return _json(_create_payment(state, agreement, method, installment_number))


def _installment_date(first_date: date, months: int) -> date:
    year, month_index = divmod(first_date.year * 12 + first_date.month - 1 + months, 12)
    month = month_index + 1
    return date(year, month, min(first_date.day, monthrange(year, month)[1]))


def _upcoming_installments(schedule: list[str], current: int, sent_date: date) -> str:
    return (
        "\n".join(
            f"{number}ª parcela: R$ {format(Decimal(amount), ',.2f').translate(str.maketrans(',.', '.,'))}"
            f" — {_installment_date(sent_date, number - current).strftime('%d/%m/%Y')}"
            for number, amount in enumerate(schedule, 1)
            if number > current
        )
        or "none"
    )


def _email_context(state: dict, payment: dict, agreement: dict) -> dict[str, str]:
    fixture = state["fixture"]
    method = str(payment["method"])
    sent_date = datetime.now(ZoneInfo("America/Sao_Paulo")).date()
    return {
        "nome": str(fixture["full_name"]),
        "credor": str(fixture.get("creditor_name") or fixture.get("institution") or ""),
        "produto": str(fixture.get("product") or ""),
        "forma_pagamento": method.upper(),
        "valor": f"R$ {str(payment['amount']).replace('.', ',')}",
        "payment_date": sent_date.strftime("%d/%m/%Y"),
        "upcoming_installments": (
            _upcoming_installments(
                agreement["installment_schedule"],
                payment["installment_number"],
                sent_date,
            )
            if method == "boleto"
            else "none"
        ),
        "installment_display": "none" if method == "pix" else "table-row",
        "codigo_pagamento": str(payment["payment_code"]),
        "payment_id": str(payment["payment_id"]),
        "agreement_id": str(payment["agreement_id"]),
        "numero_parcela": (
            "1 (entrada)"
            if payment.get("is_down_payment")
            else str(payment["installment_number"])
        ),
        "parcelas": str(agreement["installments"]),
        "is_simulation": "true",
    }


def _email_plan(
    context: dict[str, str], scope_id: int = 1, *, timeout: int = 5
) -> tuple[dict, dict[str, str]]:
    catalog = request_json(
        "/api/engine/v1/channels",
        timeout=timeout,
        **({"scope_id": scope_id} if scope_id > 1 else {}),
    )
    channels = catalog.get("channels")
    if (
        not isinstance(channels, list)
        or type(catalog.get("scope_id")) is not int
        or type(catalog.get("scope_revision")) is not int
    ):
        raise ChannelConsoleError("email_catalog_invalid")
    if catalog["scope_id"] != scope_id:
        raise ChannelConsoleError("email_catalog_scope_mismatch")
    channel = next(
        (
            item
            for item in channels
            if isinstance(item, dict) and item.get("channel") == "email"
        ),
        None,
    )
    if not channel or channel.get("enabled") is not True:
        raise ChannelConsoleError("email_channel_not_configured")
    required = channel.get("required")
    if (
        not isinstance(channel.get("template_id"), str)
        or type(channel.get("template_revision")) is not int
        or not isinstance(required, list)
        or not all(isinstance(x, str) for x in required)
    ):
        raise ChannelConsoleError("email_template_invalid")
    missing = [name for name in required if name not in context]
    if missing:
        raise ChannelConsoleError("email_template_unsupported_variables")
    return catalog, {name: context[name] for name in required}


def _portfolio_voice_dispatch(payload: dict, status_only: bool) -> dict:
    """The original send and its read-only lookup must have the same hash."""
    path = "/api/engine/v1/dispatch"
    attempts = (True,) if status_only else (False, True)
    for lookup in attempts:
        try:
            result = request_json(
                path + ("/status" if lookup else ""),
                payload,
                scope_id=payload["scope_id"],
                timeout=2 if lookup else 12,
            )
        except ChannelConsoleError as exc:
            if lookup:
                return {"status": "unknown", "code": exc.code}
            if exc.outcome_unknown or exc.code in {
                "channel_console_invalid_response",
                "channel_console_http_408",
            }:
                continue
            raise
        if all(
            result.get(key) == payload[key]
            for key in ("request_id", "decision_id", "channel")
        ) and result.get("status") in ("accepted", "failed"):
            return result
    return {"status": "unknown", "code": "voice_email_unconfirmed"}


def _dispatch_email(
    catalog: dict,
    values: dict[str, str],
    address: str,
    request_id: str,
    decision_id: str,
    scope_id: int = 1,
    *,
    recover: bool = False,
    status_only: bool = False,
) -> dict:
    channel = next(item for item in catalog["channels"] if item["channel"] == "email")
    payload = {
        "dry_run": False,
        "request_id": request_id,
        "decision_id": decision_id,
        "scope_id": catalog["scope_id"],
        "scope_revision": catalog["scope_revision"],
        "channel": "email",
        "template_id": channel["template_id"],
        "template_revision": channel["template_revision"],
        "to": address,
        "values": values,
    }
    try:
        if recover or status_only:
            result = _portfolio_voice_dispatch(payload, status_only)
        else:
            result = request_json(
                "/api/engine/v1/dispatch",
                payload,
                **({"scope_id": scope_id} if scope_id > 1 else {}),
            )
        return {
            "sent": result.get("status") == "accepted",
            "status": result.get("status")
            if result.get("status") in {"accepted", "failed", "unknown"}
            else "unknown",
            "provider_id": result.get("provider_id"),
            "code": result.get("code", "channel_console_invalid_response"),
        }
    except ChannelConsoleError as exc:
        return {
            "sent": False,
            "status": "unknown" if exc.outcome_unknown else "failed",
            "code": exc.code,
        }


def _demo_amount(value: Decimal | None, fallback: str) -> Decimal:
    try:
        if value is not None:
            amount = value
        else:
            normalized = re.sub(r"[^0-9,.-]", "", fallback)
            if "," in normalized:
                normalized = normalized.replace(".", "").replace(",", ".")
            amount = Decimal(normalized)
        if not Decimal("0") < amount <= Decimal("1000000000"):
            raise ValueError("invalid_amount")
        return amount.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
    except InvalidOperation as exc:
        raise ValueError("invalid_amount") from exc


def send_voice_demo_email(
    session_id: str,
    contact_name: str,
    creditor: str,
    debt_amount: str,
    email: str,
    latest_user_message: str,
    payment_method: str,
    installments: int,
    total_amount: Decimal | None = None,
    installment_amount: Decimal | None = None,
    *,
    scope_id: int = 1,
    product: str = "cartao_de_credito",
    status_only: bool = False,
) -> dict:
    """Send the voice DEMO values directly, without identity or session lookup."""
    if not contact_name.strip() or not creditor.strip():
        return {"sent": False, "reason": "invalid_demo_context"}
    address = email.strip().casefold()
    supplied = {
        match.group(0).casefold() for match in EMAIL_RE.finditer(latest_user_message)
    }
    if not EMAIL_RE.fullmatch(address) or address not in supplied:
        return {"sent": False, "reason": "explicit_email_required"}
    method = payment_method.strip().casefold()
    if method not in {"pix", "boleto"} or not 1 <= installments <= 10:
        return {"sent": False, "reason": "invalid_payment_terms"}
    if method == "pix" and installments != 1:
        return {"sent": False, "reason": "invalid_payment_terms"}
    try:
        total = _demo_amount(total_amount, debt_amount)
        instruction = (
            _demo_amount(installment_amount, "")
            if installment_amount is not None
            else (total / installments).quantize(
                Decimal("0.01"), rounding=ROUND_HALF_UP
            )
        )
    except ValueError as exc:
        return {"sent": False, "reason": str(exc)}
    fingerprint = hashlib.sha256(
        f"{session_id}:{address}:{method}:{installments}:{total}".encode()
    ).hexdigest()
    payment_id = f"PAY-{fingerprint[:32]}"
    context = {
        "nome": contact_name.strip(),
        "upcoming_installments": "none",
        "credor": creditor.strip(),
        "produto": product,
        "forma_pagamento": method.upper(),
        "valor": f"R$ {str(instruction).replace('.', ',')}",
        "payment_date": datetime.now(ZoneInfo("America/Sao_Paulo")).strftime(
            "%d/%m/%Y"
        ),
        "installment_display": "none" if method == "pix" else "table-row",
        "codigo_pagamento": f"DUMMY-{method.upper()}-{fingerprint.upper()[:32]}",
        "payment_id": payment_id,
        "agreement_id": f"AGR-{fingerprint[32:64]}",
        "numero_parcela": "1",
        "parcelas": str(installments),
        "is_simulation": "true",
    }
    try:
        catalog, values = _email_plan(
            context, scope_id, timeout=3 if scope_id > 1 else 5
        )
    except ChannelConsoleError as exc:
        if status_only:
            return {"sent": False, "status": "unknown", "code": exc.code}
        if scope_id > 1:
            return {"sent": False, "reason": exc.code, "dispatch_started": False}
        return {"sent": False, "reason": exc.code}
    result = _dispatch_email(
        catalog,
        values,
        address,
        str(uuid5(NAMESPACE_URL, f"voice-demo:{fingerprint}")),
        str(uuid5(NAMESPACE_URL, f"voice-demo-decision:{fingerprint}")),
        scope_id,
        recover=scope_id > 1,
        status_only=status_only,
    )
    return {
        **result,
        "recipient": "<redacted>",
        "is_simulation": True,
    }


@tool(return_direct=True)
@timed_tool
def send_payment_instruction(payment_id: str, email: str, runtime: ToolRuntime) -> str:
    """Send a simulated payment instruction to an explicitly supplied email.

    The exact address must appear in the latest human message. The backend uses
    the saved Zerai Channels email template and never persists the address.
    Only sent=true confirms provider acceptance; it does not confirm delivery.
    """
    session_id = thread_id(runtime)
    _, user_text = latest_user_message(runtime)
    return _json(
        send_payment_instruction_for_session(session_id, payment_id, email, user_text)
    )


def send_payment_instruction_for_session(
    session_id: str, payment_id: str, email: str, user_text: str
) -> dict:
    """Shared session-bound email action for chat and trusted voice adapters."""
    address = email.strip().casefold()
    supplied = {match.group(0).casefold() for match in EMAIL_RE.finditer(user_text)}
    if (
        not 3 <= len(address) <= 254
        or not EMAIL_RE.fullmatch(address)
        or address not in supplied
    ):
        return {"sent": False, "reason": "explicit_email_required"}
    key = hashlib.sha256(f"{payment_id}:{address}".encode()).hexdigest()
    with SessionStore().transaction(session_id) as state:
        if not state.get("identity_verified"):
            return {"sent": False, "reason": "identity_verification_required"}
        payment = state["payments"].get(payment_id)
        if not payment:
            return {"sent": False, "reason": "valid_payment_required"}
        agreement = _agreement(state, payment["agreement_id"])
        try:
            validate_payment_policy(state, agreement or {}, payment["method"], "email")
        except (ValueError, ArithmeticError) as exc:
            return {"sent": False, "reason": str(exc)}
        previous = next(
            (
                item
                for item in state["deliveries"].values()
                if item["idempotency_key"] == key
            ),
            None,
        )
        if previous:
            return _public(previous)
        context = _email_context(state, payment, agreement)
        scope_id = state.get("portfolio_scope_id", 1)
    try:
        catalog, values = (
            _email_plan(context, scope_id) if scope_id > 1 else _email_plan(context)
        )
    except ChannelConsoleError as exc:
        return {"sent": False, "reason": exc.code}
    delivery_id = f"OUT-{uuid4().hex}"
    request_id = str(uuid4())
    decision_id = str(uuid5(NAMESPACE_URL, f"{session_id}:{payment_id}:email"))
    delivery = {
        "sent": False,
        "delivery_id": delivery_id,
        "payment_id": payment_id,
        "channel": "email",
        "recipient": "<redacted>",
        "status": "processing",
        "is_simulation": True,
        "requested_at": datetime.now(timezone.utc).isoformat(),
        "request_id": request_id,
        "idempotency_key": key,
    }
    with SessionStore().transaction(session_id) as state:
        previous = next(
            (
                item
                for item in state["deliveries"].values()
                if item["idempotency_key"] == key
            ),
            None,
        )
        if previous:
            return _public(previous)
        state["deliveries"][delivery_id] = delivery
    update = (
        _dispatch_email(catalog, values, address, request_id, decision_id, scope_id)
        if scope_id > 1
        else _dispatch_email(catalog, values, address, request_id, decision_id)
    )
    with SessionStore().transaction(session_id) as state:
        stored = state["deliveries"].get(delivery_id)
        if stored is None:
            return {**_public(delivery), **update}
        stored.update(
            {key: value for key, value in update.items() if value is not None}
        )
        return _public(stored)


@tool
@timed_tool
def get_boleto_second_copy(
    runtime: ToolRuntime,
    agreement_id: str = "",
    installment_number: int | None = None,
) -> str:
    """Retrieve an EXISTING simulated boleto after identity verification.

    Use for 'segunda via', 'reenviar boleto' or a lost boleto. No policy_path is
    needed: this reads saved terms, never recalculates, issues or sends anything.
    The server chooses customer/debt/company scope; never pass a CPF or customer ID.
    Call without selectors when unknown; reuse agreement_id from results and ask
    only for the missing selection on agreement_selection_required or
    installment_selection_required. Only found=true authorizes returning the exact
    payment_code and amount, always identified as simulated. due_date=null means
    unavailable, not today's date. Do not claim provider acceptance or delivery.
    boleto_not_found / boleto_not_issued do not authorize a new negotiation.
    query_failed means the lookup failed, not that there is no boleto. A paid,
    cancelled or expired boleto cannot be reissued by this tool.
    """
    if not isinstance(agreement_id, str) or len(agreement_id) > 200:
        return _json({"found": False, "reason": "invalid_agreement_id"})
    if installment_number is not None and (
        type(installment_number) is not int or not 1 <= installment_number <= 360
    ):
        return _json({"found": False, "reason": "invalid_installment_number"})
    try:
        result = SessionStore().boleto_second_copy(
            thread_id(runtime), agreement_id, installment_number
        )
    except (sqlite3.Error, psycopg.Error, OSError, ValueError, KeyError, TypeError):
        result = {"found": False, "reason": "query_failed"}
    return _json(result)


@tool
@timed_tool
def get_payment_status(payment_id: str, runtime: ToolRuntime) -> str:
    """Read the persisted status of a dummy payment in the current session."""
    state = SessionStore().read(thread_id(runtime))
    if not state.get("identity_verified"):
        return _json({"found": False, "reason": "identity_verification_required"})
    payment = state["payments"].get(payment_id)
    if not payment:
        return _json({"found": False, "reason": "payment_not_found"})
    return _json(
        {
            "found": True,
            **{
                key: payment[key]
                for key in (
                    "payment_id",
                    "agreement_id",
                    "method",
                    "installment_number",
                    "amount",
                    "status",
                    "is_simulation",
                )
            },
            **(
                {"settled_at": payment["settled_at"]}
                if payment.get("settled_at")
                else {}
            ),
        }
    )


def simulate_payment_settled(session_id: str, payment_id: str) -> dict:
    """Operator-only settlement simulation; never registered as an agent tool."""
    with SessionStore().transaction(session_id, persist_payments=True) as state:
        payment = state["payments"].get(payment_id)
        if not payment:
            raise ValueError("payment_not_found")
        if payment["status"] != "settled":
            payment["status"] = "settled"
            payment["settled_at"] = datetime.now(timezone.utc).isoformat()
            agreement = _agreement(state, payment["agreement_id"])
            if agreement:
                settled = {
                    item["installment_number"]
                    for item in state["payments"].values()
                    if item["agreement_id"] == agreement["agreement_id"]
                    and item["status"] == "settled"
                }
                if settled == set(range(1, len(agreement["installment_schedule"]) + 1)):
                    agreement["status"] = "settled"
        return {
            "payment_id": payment_id,
            "status": payment["status"],
            "settled_at": payment["settled_at"],
            "is_simulation": True,
        }


PAYMENT_TOOLS = [
    generate_payment_offer,
    get_boleto_second_copy,
    send_payment_instruction,
    get_payment_status,
]
