"""Compare local graph turns against the navigation seen in the chat."""

import socket
from time import perf_counter, sleep

import pytest
from langchain.agents import create_agent
from langchain_core.messages import HumanMessage
from langgraph.checkpoint.memory import InMemorySaver

from simple_agent.services.session_store import SessionStore
from simple_agent.services.simulator_store import DEFAULT_FIXTURE, SimulatorStore
from simple_agent.tool_middleware import (
    direct_reply,
    filter_enabled_tools,
    payment_confirmation,
)
from simple_agent.tools.okf_tools import okf_index, okf_read
from simple_agent.tools.payment_tools import generate_payment_offer
from tests.unit_tests.test_direct_replies import CountingModel
from tests.unit_tests.test_pilot_journeys import assert_no_financial_action

from .test_mixed_portfolio_graph_journeys import say, use

BRANCH = "COMPANIES/laboratorio/INSTITUTIONS/carteira/PRODUTO"
POLICY_PATH = f"{BRANCH}/politicas/regra.md"
POLICY = """---
type: Policy
status: stable
policy_role: canonical
institution: Carteira
product: Produto
negotiation:
  payment_types: [cash, installment]
  max_installments: 4
  max_discount_percentage: "0"
  offer_discount_percentage: "0"
  installment_tiers:
    - {min_days_overdue: 1, max_days_overdue: 120, max_installments: 2}
    - {min_days_overdue: 121, max_days_overdue: null, max_installments: 4}
  down_payment: {allowed: true, min_amount: "50.00"}
payment:
  methods: [pix, boleto]
  methods_by_payment_type: {cash: [pix, boleto], installment: [boleto]}
  delivery_channels: [email]
---
# Política sintética
"""


class DelayedModel(CountingModel):
    def _generate(self, messages, *args, **kwargs):
        sleep(0.025)
        return super()._generate(messages, *args, **kwargs)


@pytest.fixture
def setup(isolated, monkeypatch):
    def reject_network(*args, **kwargs):
        raise AssertionError("This journey must stay local")

    monkeypatch.setattr(socket.socket, "connect", reject_network)
    monkeypatch.setenv("SESSION_BACKEND", "sqlite")
    monkeypatch.setenv("OSS_RUNTIME_WORKER_ONLY", "false")
    for name in ("PORTFOLIO_OKF_SERVICE_URL", "PORTFOLIO_OKF_SERVICE_TOKEN"):
        monkeypatch.delenv(name, raising=False)
    snapshot = "portfolio-5-synthetic"

    def seed(*, scope=5, days=30, verified=True, policy=POLICY, alternate_policy=None):
        fixture = {
            **DEFAULT_FIXTURE,
            "company": "laboratorio",
            "institution": "Carteira",
            "product": "Produto",
            "debt": {
                **DEFAULT_FIXTURE["debt"],
                "current_amount": "1200.00",
                "days_overdue": days,
            },
        }
        SimulatorStore.for_portfolio(scope).save(fixture)
        files = {
            "index.md": "# Laboratório",
            f"{BRANCH}/index.md": "# Produto",
            f"{BRANCH}/politicas/index.md": "# Políticas",
            POLICY_PATH: policy,
        }
        if alternate_policy is not None:
            files[f"{BRANCH}/outra.md"] = alternate_policy
        isolated.cache_portfolio_bundle(snapshot, files)

        def run(key, model, *, optimize):
            store = SessionStore()
            store.ensure_portfolio(key, scope, "synthetic", snapshot_id=snapshot)
            with store.transaction(key) as session:
                session.update(
                    identity_verified=verified,
                    name_context={"provided": True, "source": "form"},
                )
            graph = create_agent(
                model=model,
                tools=[okf_index, okf_read, generate_payment_offer],
                middleware=[
                    filter_enabled_tools,
                    *([payment_confirmation] if optimize else []),
                    direct_reply,
                ],
                checkpointer=InMemorySaver(),
            )

            def turn(text):
                return graph.invoke(
                    {"messages": [HumanMessage(content=text)]},
                    {"configurable": {"thread_id": key}},
                    context={
                        "portfolio_context": {
                            "scope_id": scope,
                            "tenant_id": "synthetic",
                        }
                    },
                )["messages"][-1]

            return turn

        return run

    return seed


@pytest.mark.parametrize(
    "choice,days,selection,first,second",
    [
        (
            "quero pagar à vista",
            30,
            "Pix",
            "Pix ou boleto?",
            "Resumo da sua negociação",
        ),
        (
            "quero parcelar",
            120,
            "2x",
            "até 2 pagamentos",
            "entrada mínima é de R$ 50,00",
        ),
        ("parcelado", 121, "4", "até 4 pagamentos", "entrada mínima é de R$ 50,00"),
    ],
)
def test_modality_and_next_choice_skip_the_model(
    setup, choice, days, selection, first, second
):
    run = setup(days=days)
    original = DelayedModel(
        responses=[
            use("okf_read", path=f"{BRANCH}/wrong.md"),
            use("okf_index", directory=BRANCH),
            use("okf_index", directory=f"{BRANCH}/politicas"),
            use("okf_read", path=POLICY_PATH),
            say(first),
        ]
    )
    baseline = run("baseline", original, optimize=False)
    started = perf_counter()
    assert baseline(choice).content == first
    baseline_ms = (perf_counter() - started) * 1000
    assert original.calls == 5

    candidate = CountingModel(responses=[say("unexpected model call")])
    fast = run("candidate", candidate, optimize=True)
    started = perf_counter()
    assert first in fast(choice).content
    candidate_ms = (perf_counter() - started) * 1000
    assert candidate.calls == 0
    assert_no_financial_action("candidate")
    assert "pending_payment_quote" not in SessionStore().read("candidate")

    assert second in fast(selection).content
    assert candidate.calls == 0
    if selection != "Pix":
        assert_no_financial_action("candidate")
        assert "Resumo da sua negociação" in fast("Sim, consigo").content
        assert candidate.calls == 0
    assert len(SessionStore().read("candidate")["agreements"]) == 1
    print(
        f"{choice}: baseline={baseline_ms:.1f} ms (5 × 25 ms artificial waits), "
        f"candidate={candidate_ms:.1f} ms (0 model calls)."
    )


@pytest.mark.parametrize(
    "options,choice",
    [
        ({"verified": False}, "Quero parcelar"),
        ({"scope": 7}, "Quero parcelar"),
        ({"alternate_policy": POLICY}, "Quero parcelar"),
        (
            {"policy": POLICY.replace("status: stable", "status: draft")},
            "Quero parcelar",
        ),
        (
            {
                "policy": POLICY.replace(
                    "status: stable", "status: stable\neffective_until: 2020-01-01"
                )
            },
            "Quero parcelar",
        ),
        ({}, "Quero parcelar com 15% de desconto"),
    ],
)
def test_uncertain_or_out_of_scope_turn_uses_existing_flow(setup, options, choice):
    run = setup(**options)
    model = CountingModel(responses=[say("Fluxo normal")])
    turn = run("normal", model, optimize=True)
    assert turn(choice).content == "Fluxo normal"
    assert model.calls == 1
    assert_no_financial_action("normal")


def test_followup_requires_the_receipt_of_the_pinned_snapshot(setup):
    model = CountingModel(responses=[say("Fluxo normal")])
    turn = setup()("stale", model, optimize=True)
    assert "até 2 pagamentos" in turn("Quero parcelar").content
    with SessionStore().transaction("stale") as state:
        state["snapshot_id"] = "portfolio-5-new"
    assert turn("2x").content == "Fluxo normal"
    assert model.calls == 1
    assert_no_financial_action("stale")
