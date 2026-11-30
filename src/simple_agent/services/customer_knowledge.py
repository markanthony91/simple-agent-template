"""Resolve navigation context from actual directories in the session's OKF snapshot.

This identifies a branch, not a commercial policy or permission to make an offer.
"""

import os
from pathlib import Path

from simple_agent.services.okf_service import OKFService
from simple_agent.services.okf_store import PersistentOKFStore


def customer_knowledge(state: dict, *, institution_root: bool = False) -> dict:
    fixture = state["fixture"]
    company = fixture.get("company") or fixture.get("debt", {}).get("company")
    context = {
        "company": company,
        "company_source": "customer" if company else None,
        "okf_directory": None,
        "okf_context_status": "unavailable",
    }
    snapshot = state.get("snapshot_id")
    if not snapshot:
        return context
    try:
        service = OKFService(PersistentOKFStore().bundle_root(snapshot))

        def key(value):
            return service._normalize(str(value or "")).replace(" ", "")

        def children(directory, name=None):
            directories, _ = service._get_child_directories_and_concepts(directory)
            for path in directories:
                if name is None or key(Path(path).name) == key(name):
                    # Preserve on-disk spelling and enforce the bundle boundary.
                    yield service.canonical_directory(path)

        institution = fixture.get("institution")
        product = fixture.get("product")
        scope = state.get("portfolio_scope_id")
        raw_pilot = (
            type(scope) is int
            and scope > 1
            and str(scope) in [item.strip() for item in os.getenv("OKF_RAW_PILOT_SCOPE_ID", "").split(",")]
        )
        institutions = []
        if raw_pilot and key(institution):
            institutions = [
                path
                for root in children("", "INSTITUTIONS")
                for path in children(root, institution)
            ]
            if institution_root and institutions:
                if len(institutions) == 1:
                    context.update(okf_directory=institutions[0], okf_context_status="resolved")
                else:
                    context["okf_context_status"] = "ambiguous"
                return context
        matches = []
        if key(institution) and key(product):
            for companies in children("", "COMPANIES"):
                for operator in children(companies, company):
                    for institution_group in children(operator, "INSTITUTIONS"):
                        for creditor in children(institution_group, institution):
                            for directory in children(creditor, product):
                                matches.append((Path(operator).name, directory))
                                if len(matches) > 1:
                                    context["okf_context_status"] = "ambiguous"
                                    return context
        context["okf_context_status"] = "not_found"
        if matches:
            matched_company, directory = matches[0]
            if raw_pilot and institution_root:
                directory = Path(directory).parent.as_posix()
            context.update(
                company=company or matched_company,
                company_source="customer" if company else "okf_snapshot",
                okf_directory=directory,
                okf_context_status="resolved",
            )
        elif institutions and key(product):
            directories = [
                directory
                for creditor in institutions
                for directory in children(creditor, product)
            ]
            if len(directories) == 1:
                context.update(okf_directory=directories[0], okf_context_status="resolved")
            elif directories:
                context["okf_context_status"] = "ambiguous"
    except (OSError, ValueError):
        # Unavailable knowledge must not turn successful identity verification
        # into an error. Normal OKF navigation remains available to the agent.
        context["okf_context_status"] = "unavailable"
    return context
