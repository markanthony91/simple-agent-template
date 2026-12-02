"""The v7 overdue limits authorize only the declared terms."""

import pytest
import yaml

from simple_agent.services.session_store import SessionStore
from simple_agent.tools.payment_tools import generate_payment_offer

from .test_collection_identity_gates import call
from .test_modality_policy_contract import prepare
from .test_pilot_journeys import PATH, assert_no_financial_action, read_policy


def v7_offer(
    store, key, days, basis=None, *, amount="5873.42", principal_balance=None, **terms
):
    rt, _ = prepare(store, key, days=days, amount=amount)
    if principal_balance is not None:
        with SessionStore().transaction(key) as state:
            state["fixture"]["debt"]["principal_balance"] = principal_balance
    path = store.bundle_root(store.active_bundle_id()) / PATH
    _, header, body = path.read_text().split("---", 2)
    meta = yaml.safe_load(header)
    meta["negotiation"] = {
        "payment_types": ["cash", "installment"],
        "max_installments": 4,
        "max_discount_percentage": "80",
        "min_negotiated_amount": "50.00",
        "min_installment_amount": "50.00",
        "down_payment": {"allowed": True, "min_amount": "50.00"},
        "installment_tiers": [
            {"min_days_overdue": 1, "max_days_overdue": 120, "max_installments": 2},
            {"min_days_overdue": 121, "max_days_overdue": 180, "max_installments": 4},
            {"min_days_overdue": 182, "max_days_overdue": None, "max_installments": 4},
        ],
        "by_payment_type": {
            "cash": {
                "max_discount_percentage": "80",
                "max_discount_tiers": [
                    {
                        "min_days_overdue": 1,
                        "max_days_overdue": 120,
                        "max_discount_percentage": "60",
                    },
                    {
                        "min_days_overdue": 121,
                        "max_days_overdue": 180,
                        "max_discount_percentage": "70",
                    },
                    {
                        "min_days_overdue": 182,
                        "max_days_overdue": None,
                        "max_discount_percentage": "80",
                    },
                ],
            },
            "installment": {
                "max_discount_percentage": "50",
                "max_discount_tiers": [
                    {
                        "min_days_overdue": 1,
                        "max_days_overdue": 120,
                        "max_discount_percentage": "30",
                    },
                    {
                        "min_days_overdue": 121,
                        "max_days_overdue": 180,
                        "max_discount_percentage": "40",
                    },
                    {
                        "min_days_overdue": 182,
                        "max_days_overdue": None,
                        "max_discount_percentage": "50",
                    },
                ],
            },
        },
    }
    meta["payment"] = {
        "methods": ["pix", "boleto"],
        "methods_by_payment_type": {
            "cash": ["pix", "boleto"],
            "installment": ["boleto"],
        },
        "delivery_channels": ["email"],
    }
    if basis:
        meta["negotiation"]["by_payment_type"]["cash"]["discount_basis"] = basis
    path.write_text("---\n" + yaml.safe_dump(meta) + "---" + body)
    read_policy(rt)
    return call(generate_payment_offer, rt, policy_path=PATH, **terms)


def test_v7_pix_and_boleto_and_boundaries(isolated):
    pix = v7_offer(isolated, "v7-pix", 174, payment_type="cash", method="pix")
    assert (
        pix["simulated"]
        and not pix["created"]
        and pix["offer"]["discount_percentage"] == "0"
    )
    boleto = v7_offer(
        isolated,
        "v7-boleto",
        174,
        payment_type="installment",
        method="boleto",
        installments=4,
        down_payment_amount="50.00",
    )
    assert (
        boleto["simulated"]
        and not boleto["created"]
        and boleto["offer"]["installment_schedule"]
        == [
            "50.00",
            "1941.14",
            "1941.14",
            "1941.14",
        ]
    )
    missing = v7_offer(
        isolated,
        "v7-entry",
        174,
        payment_type="installment",
        method="boleto",
        installments=4,
    )
    assert missing == {
        "created": False,
        "reason": "down_payment_required",
        "minimum_down_payment_amount": "50.00",
    }
    excess = v7_offer(
        isolated,
        "v7-too-many",
        50,
        payment_type="installment",
        method="boleto",
        installments=4,
        down_payment_amount="50.00",
    )
    assert excess == {"created": False, "reason": "policy_terms_exceeded"}
    missing_basis = v7_offer(
        isolated,
        "v7-discount",
        174,
        payment_type="cash",
        method="pix",
        discount_percentage="20",
    )
    assert missing_basis == {"created": False, "reason": "policy_terms_undefined"}
    discounted = v7_offer(
        isolated,
        "v7-discount-declared",
        174,
        basis="current_amount",
        payment_type="cash",
        method="pix",
        discount_percentage="20",
    )
    assert (
        discounted["simulated"]
        and not discounted["created"]
        and discounted["offer"]["discount_percentage"] == "20"
    )
    out_of_range = v7_offer(
        isolated,
        "v7-discount-cap",
        174,
        basis="current_amount",
        payment_type="cash",
        method="pix",
        discount_percentage="71",
    )
    assert out_of_range == {"created": False, "reason": "policy_terms_exceeded"}
    day_181 = v7_offer(isolated, "v7-gap", 181, payment_type="cash", method="pix")
    assert day_181 == {"created": False, "reason": "policy_terms_undefined"}


@pytest.mark.parametrize(
    "basis,principal,requested,expected",
    [
        ("principal_balance", "1000.00", "10", "1100.00"),
        ("current_amount", "1000.00", "10", "1080.00"),
        ("principal_balance", None, None, "1200.00"),
        ("principal_balance", None, "10", "principal_balance_unavailable"),
        ("principal_balance", "0", "10", "invalid_principal_balance"),
        ("principal_balance", "1200.01", "10", "invalid_principal_balance"),
        ("principal_balance", "1000.001", "10", "invalid_principal_balance"),
        ("principal_balance", "unknown", "10", "invalid_principal_balance"),
        ("principal_balance", "1000.00", "60.01", "policy_terms_exceeded"),
        (None, "1000.00", "10", "policy_terms_undefined"),
    ],
)
def test_v7_discount_principal_basis_accounts_for_remaining_charges(
    isolated, basis, principal, requested, expected
):
    key = "principal-basis"
    result = v7_offer(
        isolated,
        key,
        60,
        basis,
        amount="1200.00",
        principal_balance=principal,
        payment_type="cash",
        method="pix",
        **({"discount_percentage": requested} if requested is not None else {}),
    )
    assert result["created"] is False
    if expected in {"1100.00", "1080.00", "1200.00"}:
        assert result["simulated"]
        assert result["offer"]["negotiated_amount"] == expected
        assert result["offer"]["installment_schedule"] == [expected]
    else:
        assert result["reason"] == expected
    assert_no_financial_action(key)
