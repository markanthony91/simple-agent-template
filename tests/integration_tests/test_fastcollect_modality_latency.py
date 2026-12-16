"""Compare local graph turns against the navigation seen in the chat."""

import json
import socket
from functools import wraps
from time import perf_counter, sleep

import pytest
from langchain.agents import create_agent
from langchain_core.messages import HumanMessage
from langgraph.checkpoint.memory import InMemorySaver

from simple_agent.services import negotiation_presentation, payment_quote
from simple_agent.services.session_store import SessionStore
from simple_agent.services.simulator_store import DEFAULT_FIXTURE, SimulatorStore
from simple_agent.tool_middleware import (
    direct_reply,
    filter_enabled_tools,
    payment_confirmation,
)
from simple_agent.tools.collection_tools import verify_and_get_customer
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
USEDIGI_BRANCH = "INSTITUTIONS/carteira/PRODUTO"
USEDIGI_POLICY_PATH = f"{USEDIGI_BRANCH}/politicas/regra.md"
USEDIGI_POLICY = """---
type: Policy
status: published
policy_role: canonical
institution: Carteira
product: Produto
negotiation:
  payment_types: [cash, installment]
  max_installments: 3
  max_discount_percentage: "0"
  offer_discount_percentage: "0"
payment:
  methods: [pix, boleto]
  methods_by_payment_type: {cash: [pix], installment: [boleto]}
  delivery_channels: [email]
---
# Política sintética de consignado
"""
USEDIGI_TEN_PAYMENT_POLICY = USEDIGI_POLICY.replace(
    "  max_installments: 3",
    '  max_installments: 10\n  min_installment_amount: "50.00"\n'
    '  down_payment: {allowed: true, min_percentage: "10"}',
)
USEDIGI_THIRTY_PAYMENT_POLICY = USEDIGI_TEN_PAYMENT_POLICY.replace(
    "max_installments: 10", "max_installments: 30"
)
USEDIGI_MAXIMUM_TERM_WORKFLOW = (
    "Ao escolher parcelar sem informar a quantidade, simule o maior prazo efetivo. "
    "Ao pedir um prazo indisponível, explique o limite sem trocar a escolha.\n"
    "```installment-quote\nO total da proposta é de {{total_amount}}.\n"
    "{{installment_terms}}\nPodemos fechar o acordo nessas condições?\n```"
)
USEDIGI_CASH_ONLY_POLICY = USEDIGI_POLICY.replace(
    "payment_types: [cash, installment]", "payment_types: [cash]"
).replace("max_installments: 3", "max_installments: 1")
MULTI_METHOD_POLICY = POLICY.replace(
    "installment: [boleto]", "installment: [pix, boleto]"
)
TEN_PAYMENT_POLICY = MULTI_METHOD_POLICY.replace(
    "max_installments: 4", "max_installments: 10"
).replace("max_installments: 2}", "max_installments: 10}")
TWO_PAYMENT_CHOICES = [
    "2x",
    "2 x",
    "2×",
    "duas vezes",
    "2 vezes",
    "em 2x",
    "2 parcelas",
    "2 vzs",
    "2 veis",
    "pode se em duas vese",
    "duas parcela dá?",
    "pode ser em duas vezes",
]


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

    def seed(
        *,
        scope=5,
        days=30,
        verified=True,
        policy=POLICY,
        alternate_policy=None,
        amount="1200.00",
        form=True,
        principal_demo=False,
        release="synthetic",
        allowed_tools=None,
        tenant="synthetic",
        conversation_pilot=False,
        active_workflow=None,
    ):
        snapshot = f"portfolio-{scope}-{release}"
        branch = USEDIGI_BRANCH if scope == 2 else BRANCH
        policy_path = USEDIGI_POLICY_PATH if scope == 2 else POLICY_PATH
        if scope == 2:
            monkeypatch.setenv("OKF_RAW_PILOT_SCOPE_ID", "2")
        fixture = {
            **DEFAULT_FIXTURE,
            "company": "laboratorio",
            "institution": "Carteira",
            "product": "Produto",
            "debt": {
                **DEFAULT_FIXTURE["debt"],
                "current_amount": amount,
                "days_overdue": days,
                **({"principal_balance": amount} if principal_demo else {}),
            },
        }
        if not verified:
            fixture["identity_policy"] = {"cpf_mode": "first3", "secondary": "none"}
        SimulatorStore.for_portfolio(scope).save(fixture)
        files = {
            "index.md": "# Laboratório",
            f"{branch}/index.md": "# Produto",
            f"{branch}/politicas/index.md": "# Políticas",
            policy_path: policy,
        }
        if alternate_policy is not None:
            files[f"{branch}/outra.md"] = alternate_policy
        isolated.cache_portfolio_bundle(snapshot, files)

        def run(key, model, *, optimize):
            store = SessionStore()
            store.ensure_portfolio(key, scope, "synthetic", snapshot_id=snapshot)
            with store.transaction(key) as session:
                session["identity_verified"] = verified
                if form:
                    session["name_context"] = {"provided": True, "source": "form"}
                if principal_demo:
                    session["fastcollect_principal_demo"] = True
            graph = create_agent(
                model=model,
                tools=[
                    okf_index,
                    okf_read,
                    generate_payment_offer,
                    *([verify_and_get_customer] if not verified else []),
                ],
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
                            "tenant_id": tenant,
                        },
                        **(
                            {"allowed_tools": allowed_tools}
                            if allowed_tools is not None
                            else {}
                        ),
                        "fastcollect_conversation_pilot": conversation_pilot,
                        **(
                            {"active_workflow": active_workflow}
                            if active_workflow
                            else {}
                        ),
                    },
                )["messages"][-1]

            return turn

        return run

    return seed


PRINCIPAL_DEMO_POLICY = POLICY.replace(
    '  max_discount_percentage: "0"\n  offer_discount_percentage: "0"\n',
    """  max_discount_percentage: "40"
  by_payment_type:
    cash:
      max_discount_percentage: "40"
      discount_basis: principal_balance
      max_discount_tiers:
        - {min_days_overdue: 31, max_days_overdue: 60, max_discount_percentage: "40"}
    installment:
      max_discount_percentage: "0"
      offer_discount_percentage: "0"
""",
)


def test_fastcollect_principal_demo_three_conversations_follow_the_pinned_policy(setup):
    policy = PRINCIPAL_DEMO_POLICY
    original = setup(days=60, policy=policy, principal_demo=True, release="original")
    model = CountingModel(responses=[say("unexpected model call")])
    discounted = original("explicit-10", model, optimize=True)
    assert "prefere Pix ou boleto" in discounted("Quero pagar à vista").content
    assert "prefere Pix ou boleto" in discounted("Consigo 10% de desconto?").content
    quote = discounted("Pix").content
    assert "R$ 1.080,00" in quote and "R$ 120,00" in quote
    assert_no_financial_action("explicit-10")
    original_question = discounted(
        "Se eu pagar à vista via Pix, tenho 10% de desconto? "
        "Só quero consultar a condição por enquanto."
    ).content
    assert "R$ 1.080,00" in original_question and "DUMMY-" not in original_question
    assert_no_financial_action("explicit-10")

    full = original("no-discount", model, optimize=True)
    full("Quero pagar à vista")
    assert "DUMMY-BOLETO-" in full("Boleto").content
    assert (
        next(iter(SessionStore().read("no-discount")["agreements"].values()))[
            "discount_percentage"
        ]
        == "0"
    )

    revised = setup(
        days=60,
        policy=policy.replace('"40"', '"5"').replace(
            "cash: [pix, boleto]", "cash: [pix]"
        ),
        principal_demo=True,
        release="revised",
    )
    limited = revised("new-policy", model, optimize=True)
    assert (
        "limite de desconto é de 5%"
        in limited("Consigo 10% de desconto à vista?").content
    )
    assert_no_financial_action("new-policy")
    assert "R$ 1.140,00" in limited("Consigo 5% de desconto à vista?").content
    assert_no_financial_action("new-policy")
    assert "DUMMY-PIX-" in limited("Aceito").content
    assert "DUMMY-PIX-" in discounted("Aceito").content
    for key, release, total, percent in (
        ("explicit-10", "original", "1080.00", "10"),
        ("no-discount", "original", "1200.00", "0"),
        ("new-policy", "revised", "1140.00", "5"),
    ):
        state = SessionStore().read(key)
        assert state["snapshot_id"] == f"portfolio-5-{release}"
        assert len(state["agreements"]) == len(state["payments"]) == 1
        assert not state["deliveries"]
        agreement = next(iter(state["agreements"].values()))
        assert agreement["discount_percentage"] == percent
        assert agreement["negotiated_amount"] == total
        print(f"{key}: ${total}, desconto {percent}%, política {release}")
    assert model.calls == 0


def test_fastcollect_principal_demo_blocks_an_unrequested_model_discount(setup):
    run = setup(days=60, policy=PRINCIPAL_DEMO_POLICY, principal_demo=True)
    model = CountingModel(
        responses=[
            use(
                "generate_payment_offer",
                policy_path=POLICY_PATH,
                payment_type="cash",
                method="pix",
                discount_percentage="10",
            )
        ]
    )
    key = "unrequested-discount"
    turn = run(key, model, optimize=True)
    turn("Quero pagar à vista")
    reply = turn("Quais são minhas opções?").content
    assert "percentual de desconto que você tenha solicitado" in reply
    assert "?" not in reply
    assert "pending_payment_quote" not in SessionStore().read(key)
    assert_no_financial_action(key)


def test_fastcollect_rogerio_asks_about_discount_then_states_the_percentage(setup):
    model = CountingModel(responses=[say("unexpected model call")])
    key = "rogerio-discount"
    turn = setup(days=60, policy=PRINCIPAL_DEMO_POLICY, principal_demo=True)(
        key, model, optimize=True
    )
    assert "prefere Pix ou boleto" in turn("Quero a vista").content
    original = turn("Boleto").content
    assert "R$ 1.200,00" in original and "DUMMY-" not in original
    reply = turn("Quero desconto").content
    assert "boleto" in reply and "até 40%" in reply and "?" not in reply
    assert_no_financial_action(key)

    quote = turn("20%").content
    assert "boleto" in quote and "R$ 960,00" in quote
    assert "R$ 240,00" in quote and "DUMMY-" not in quote
    assert_no_financial_action(key)
    assert "DUMMY-BOLETO-" in turn("Aceito").content
    assert model.calls == 0


@pytest.mark.parametrize("select_first", [True, False])
def test_fastcollect_discount_refusal_keeps_the_same_method(setup, select_first):
    model = CountingModel(responses=[say("unexpected model call")])
    key = "discount-limit"
    turn = setup(days=60, policy=PRINCIPAL_DEMO_POLICY, principal_demo=True)(
        key, model, optimize=True
    )
    turn("Quero a vista")
    if select_first:
        turn("Boleto")
        turn("Quero desconto")
        refusal = turn("41%").content
    else:
        turn("Quero desconto")
        assert "prefere Pix ou boleto" in turn("41%").content
        refusal = turn("Boleto").content
    assert "Para o boleto à vista, o limite de desconto é de 40%." in refusal
    assert "Os 41% que você pediu ficam acima desse limite." in refusal
    assert "?" not in refusal
    assert "Informe outra opção" not in refusal
    assert_no_financial_action(key)
    assert "R$ 960,00" in turn("20%").content
    assert_no_financial_action(key)
    assert model.calls == 0


@pytest.mark.parametrize("method,single_method", [("pix", True), ("boleto", False)])
@pytest.mark.parametrize("invalid_wording", [False, True])
def test_fastcollect_resume_discount_after_ack(
    setup, monkeypatch, method, single_method, invalid_wording
):
    if single_method:
        policy = PRINCIPAL_DEMO_POLICY.replace("cash: [pix, boleto]", "cash: [pix]")
    else:
        policy = PRINCIPAL_DEMO_POLICY
    label = "Pix" if method == "pix" else method
    refusal = "41% ultrapassa o teto de 40%."
    resume = (
        "dá para rever outra condição dentro do limite."
        if single_method
        else "podemos avaliar uma condição diferente respeitando o limite."
    )
    stages = []

    def generate(context, instruction, data, *, max_tokens, timeout=2):
        stage = data["etapa"]
        stages.append(stage)
        if stage == "discount_refusal":
            assert data["teto"] == "40%" and data["pedido"] == "41%"
            assert "reconheceu" not in instruction
            if invalid_wording:
                return refusal.rstrip(".") + ", mas consigo dar esse desconto."
            return refusal
        if stage == "discount_resume":
            assert set(data) == {"etapa", "tarefa", "exemplo_de_redação"}
            assert "Não use números" in data["tarefa"]
            if invalid_wording:
                return "a condição anterior segue fora do limite e vou fechar outra."
            return resume
        return "pratico"

    monkeypatch.setattr(negotiation_presentation, "_generate", generate)
    model = CountingModel(responses=[say("unexpected model call")])
    key = "discount-resume"
    turn = setup(days=60, policy=policy, principal_demo=True, conversation_pilot=True)(
        key, model, optimize=True
    )
    rejected = turn(f"41% à vista via {method}").content
    assert (rejected == f"No {label} à vista, {refusal}") is not invalid_wording
    assert "41%" in rejected and "40%" in rejected
    before = SessionStore().read(key).get("pending_payment_quote")
    for answer in ("Aceito", "Tudo bem"):
        continued = turn(answer).content
        assert (continued == f"No {label} à vista, {resume}") is not invalid_wording
        assert method in continued.casefold()
        assert SessionStore().read(key).get("pending_payment_quote") == before
        assert_no_financial_action(key)
    quote = turn("20%").content
    assert method in quote.casefold()
    assert "R$ 960,00" in quote and "R$ 240,00" in quote
    assert_no_financial_action(key)
    assert f"DUMMY-{method.upper()}-" in turn("Aceito").content
    assert stages[:3] == ["discount_refusal", "discount_resume", "discount_resume"]
    assert model.calls == 0


@pytest.mark.parametrize(
    "method,change,proposal_text,expected_method",
    [
        ("boleto", None, "e se for 20?", "boleto"),
        ("pix", None, "e com 20% de desconto?", "pix"),
        ("boleto", "Troca para o Pix, por favor.", "20%", "pix"),
        ("pix", None, "20% via boleto", "boleto"),
    ],
)
def test_fastcollect_keeps_cash_terms_after_an_interruption(
    setup, method, change, proposal_text, expected_method
):
    side_reply = say("O horário de atendimento depende do canal escolhido.")
    model = CountingModel(responses=[side_reply])
    key = "discount-after-interruption"
    turn = setup(days=60, policy=PRINCIPAL_DEMO_POLICY, principal_demo=True)(
        key, model, optimize=True
    )
    assert "40%" in turn(f"41% à vista via {method}").content
    assert turn("Qual é o horário de atendimento?").content == side_reply.content
    if change:
        turn(change)
    quote = turn(proposal_text)
    assert expected_method in quote.content.casefold()
    assert "R$ 960,00" in quote.content and "R$ 240,00" in quote.content
    assert_no_financial_action(key)
    assert f"DUMMY-{expected_method.upper()}-" in turn("Aceito").content


@pytest.mark.parametrize(
    "end",
    ["Prefiro encerrar a negociação por hoje", "Na verdade, quero parcelar", None],
)
def test_fastcollect_interruption_never_authorizes_a_stale_quote(setup, end):
    model = CountingModel(responses=[say("O horário de atendimento depende do canal.")])
    key = "old-cash-quote"
    turn = setup(days=60, policy=PRINCIPAL_DEMO_POLICY, principal_demo=True)(
        key, model, optimize=True
    )
    assert turn("10% à vista via boleto").additional_kwargs.get("payment_quote_id")
    assert "40%" in turn("41%").content
    if end:
        turn(end)
    turn("Qual é o horário de atendimento?")
    turn("Aceito")
    assert_no_financial_action(key)
    assert not SessionStore().read(key).get("pending_payment_quote")
    if end:
        assert not turn("e se for 20?").additional_kwargs.get("payment_quote_id")
        assert not SessionStore().read(key).get("cash_negotiation")


@pytest.mark.parametrize("scenario", ["date", "unsupported_method"])
def test_fastcollect_requires_units_or_a_valid_method_when_ambiguous(setup, scenario):
    policy = PRINCIPAL_DEMO_POLICY
    if scenario == "unsupported_method":
        policy = policy.replace("cash: [pix, boleto]", "cash: [boleto]")
    model = CountingModel(responses=[say("Pode esclarecer o que quis dizer?")])
    key = "ambiguous-cash-terms"
    turn = setup(days=60, policy=policy, principal_demo=True)(key, model, optimize=True)
    assert "40%" in turn("41% à vista via boleto").content
    if scenario == "date":
        turn("Em qual dia vence?")
        turn("Ok")
    else:
        turn("Prefiro Pix")
    assert not turn("e se for 20?").additional_kwargs.get("payment_quote_id")
    assert not SessionStore().read(key).get("pending_payment_quote")
    assert_no_financial_action(key)
    if scenario == "date":
        assert "R$ 960,00" in turn("20%").content


@pytest.mark.parametrize(
    "split,message,quantity,schedule",
    [
        (False, "Quero simular em 2 vezes no boleto.", 2, ["625.00", "625.00"]),
        (True, "Pode ser em duas vezes.", 2, ["625.00", "625.00"]),
        (
            False,
            "Pode simular em 3 vezes no boleto?",
            3,
            ["416.67", "416.67", "416.66"],
        ),
    ],
)
def test_usedigi_resolves_the_policy_before_simulation(
    setup, split, message, quantity, schedule
):
    run = setup(scope=2, days=90, policy=USEDIGI_POLICY, amount="1250.00")
    model_simulation = use(
        "generate_payment_offer",
        payment_type="installment",
        method="boleto",
        installments=quantity,
        policy_path=USEDIGI_POLICY_PATH,
    )
    lookup = [
        use("okf_index", directory=USEDIGI_BRANCH),
        use("okf_read", path=USEDIGI_POLICY_PATH),
    ]
    original = CountingModel(
        responses=[
            *lookup,
            *([say("Em quantos pagamentos você quer seguir?")] if split else []),
            model_simulation,
        ]
    )
    baseline = run("baseline-usedigi", original, optimize=False)
    if split:
        baseline("Quero parcelar")
    original_quote = baseline(message).content
    assert original.calls == (4 if split else 3)
    assert_no_financial_action("baseline-usedigi")

    candidate = CountingModel(responses=[say("Chamada inesperada")])
    fast = run("candidate-usedigi", candidate, optimize=True)
    if split:
        assert "via boleto, em até 3 pagamentos" in fast("Quero parcelar").content
        assert_no_financial_action("candidate-usedigi")
    assert fast(message).content == original_quote
    assert "confirme esta proposta" in original_quote
    assert_no_financial_action("candidate-usedigi")
    accepted = fast("Aceito").content
    assert "DUMMY-BOLETO-" in accepted
    state = SessionStore().read("candidate-usedigi")
    payment = next(iter(state["payments"].values()))
    agreement = next(iter(state["agreements"].values()))
    assert payment["is_simulation"]
    assert agreement["installment_schedule"] == schedule
    assert [len(state[k]) for k in ("agreements", "payments", "deliveries")] == [
        1,
        1,
        0,
    ]
    assert candidate.calls == 0


@pytest.mark.parametrize(
    "opening",
    [
        "Posso parcelar?",
        "Dá para parcelar o saldo?",
        "pode ser parcelado?",
        "Poderia ser parcelado?",
        "Tem como parcelar?",
        "Dá pra parcelar?",
        "Aceita parcelamento?",
        "Em quantas vezes posso parcelar?",
        "Quantas parcelas estão disponíveis?",
        "Qual é o limite de parcelas?",
    ],
)
def test_usedigi_generic_installment_request_uses_policy_over_workflow(setup, opening):
    model = CountingModel(
        responses=[
            use("okf_read", path=USEDIGI_POLICY_PATH),
            say("O máximo é de 5 parcelas."),
        ]
    )
    turn = setup(
        scope=2,
        days=90,
        amount="1250.00",
        policy=USEDIGI_TEN_PAYMENT_POLICY,
        active_workflow="O teto deste workflow é de 5 parcelas.",
    )("usedigi-policy-first", model, optimize=True)

    assert turn(opening).content == "O parcelamento é via boleto, em até 10 pagamentos."
    assert "pending_payment_quote" not in SessionStore().read("usedigi-policy-first")
    assert model.calls == 0


@pytest.mark.parametrize(
    "opening",
    [
        "quero parcelar",
        "eu gostaria de parcelar",
        "queria parcelar a minha dívida",
        "Eu prefiro pagar parcelado.",
    ],
)
def test_usedigi_uses_workflow_for_initial_installment_offer(setup, opening):
    model = CountingModel(
        responses=[
            use(
                "generate_payment_offer",
                payment_type="installment",
                method="boleto",
                installments=3,
                policy_path=USEDIGI_POLICY_PATH,
            ),
        ],
    )
    key = "usedigi-initial-workflow-quote"
    turn = setup(
        scope=2,
        amount="1250.00",
        policy=USEDIGI_POLICY,
        active_workflow=(
            "Ao escolher parcelar, simule o maior prazo permitido pela política.\n"
            "```installment-quote\nO total da proposta é de {{total_amount}}.\n"
            "{{installment_terms}}\nPodemos fechar o acordo nessas condições?\n```"
        ),
    )(key, model, optimize=True)

    preview = turn(opening)
    offer = SessionStore().read(key)["pending_payment_quote"]["offer"]
    assert offer["installments"] == 3
    assert preview.content.splitlines()[:2] == [
        "O total da proposta é de R$ 1.250,00.",
        "Boleto em 3 parcelas de aproximadamente R$ 416,67",
    ]
    assert preview.additional_kwargs["payment_quote_id"] == offer["offer_id"]
    assert model.calls == 1
    assert_no_financial_action(key)

    assert "DUMMY-BOLETO-" in turn("sim").content
    agreements = SessionStore().read(key)["agreements"]
    assert len(agreements) == 1
    assert next(iter(agreements.values()))["installment_schedule"] == [
        "416.67",
        "416.67",
        "416.66",
    ]


@pytest.mark.parametrize(("floor", "limit"), [("50.00", 25), ("0.00", 30)])
def test_usedigi_workflow_receives_the_effective_installment_limit(setup, floor, limit):
    class LimitAwareModel(CountingModel):
        def _generate(self, messages, *args, **kwargs):
            assert any(
                message.type == "system"
                and f"Limite efetivo validado para o parcelamento deste contrato: {limit} pagamentos"
                in message.content
                for message in messages
            )
            return super()._generate(messages, *args, **kwargs)

    model = LimitAwareModel(
        responses=[
            use(
                "generate_payment_offer",
                payment_type="installment",
                method="boleto",
                installments=limit,
                policy_path=USEDIGI_POLICY_PATH,
            )
        ]
    )
    key = "usedigi-initial-effective-limit"
    turn = setup(
        scope=2,
        amount="1250.00",
        policy=USEDIGI_THIRTY_PAYMENT_POLICY.replace(
            'min_installment_amount: "50.00"', f'min_installment_amount: "{floor}"'
        ),
        active_workflow=USEDIGI_MAXIMUM_TERM_WORKFLOW,
    )(key, model, optimize=True)

    preview = turn("parcelar")
    offer = SessionStore().read(key)["pending_payment_quote"]["offer"]
    assert offer["installments"] == limit
    assert offer["negotiated_amount"] == "1250.00"
    if limit == 25:
        assert offer["installment_schedule"] == ["50.00"] * 25
    assert preview.additional_kwargs["payment_quote_id"] == offer["offer_id"]
    assert model.calls == 1
    assert_no_financial_action(key)


@pytest.mark.parametrize(
    ("opening", "payment_request", "correction"),
    [
        ("Empréstimo consignado", "parcelar", "não falei sobre parcelamento"),
        (
            "quero parcelar minha dívida",
            "pode seguir com o que pedi",
            "eu não pedi pra parcelar",
        ),
        (
            "quero consultar meu contrato",
            "quero dividir o que devo",
            "na verdade, só queria entender essa parcela",
        ),
        (
            "Empréstimo consignado",
            "quero pagar parcelado",
            "não solicitei nenhuma proposta, só queria consultar o contrato",
        ),
    ],
)
def test_usedigi_waits_after_identity_and_withdraws_a_corrected_quote(
    setup, opening, payment_request, correction
):
    class QuoteAwareModel(CountingModel):
        def bind_tools(self, tools, *args, **kwargs):
            self._call_state["quote_available"] = any(
                tool.name == "generate_payment_offer" for tool in tools
            )
            return super().bind_tools(tools, *args, **kwargs)

        def _generate(self, messages, *args, **kwargs):
            if self.calls in {2, 3, 4, 6, 7}:
                assert self._call_state["quote_available"] is False
                assert all(
                    "Limite efetivo validado" not in message.content
                    for message in messages
                    if message.type == "system"
                )
            if self.calls == 5:
                assert self._call_state["quote_available"] is True
            if self.calls in {4, 7}:
                reason = (
                    "quote_during_identity_verification"
                    if self.calls == 4
                    else "quote_withdrawn_by_customer"
                )
                assert messages[-1].type == "tool"
                assert reason in messages[-1].content
            return super()._generate(messages, *args, **kwargs)

    def offer():
        return use(
            "generate_payment_offer",
            payment_type="installment",
            method="boleto",
            policy_path=USEDIGI_POLICY_PATH,
            installments=3,
        )

    model = QuoteAwareModel(
        responses=[
            say("Pode informar os três primeiros dígitos?"),
            use("verify_and_get_customer", cpf="123"),
            use("okf_read", path=USEDIGI_POLICY_PATH),
            offer(),
            say("A parcela apresentou uma divergência no processamento."),
            offer(),
            offer(),
            say("Vamos voltar à consulta do contrato."),
        ]
    )
    key = "usedigi-after-identification"
    turn = setup(
        scope=2,
        verified=False,
        amount="1250.00",
        policy=USEDIGI_POLICY,
        active_workflow=(
            "Após a identificação, contextualize o contrato e aguarde a reação. "
            + USEDIGI_MAXIMUM_TERM_WORKFLOW
        ),
    )(key, model, optimize=True)

    turn(opening)
    assert (
        turn("123").content == "A parcela apresentou uma divergência no processamento."
    )
    state = SessionStore().read(key)
    assert state["identity_verified"]
    assert "pending_payment_quote" not in state
    assert_no_financial_action(key)

    preview = turn(payment_request)
    assert preview.additional_kwargs["payment_quote_id"]
    assert (
        SessionStore().read(key)["pending_payment_quote"]["offer"]["installments"] == 3
    )

    assert turn(correction).content == "Vamos voltar à consulta do contrato."
    assert "pending_payment_quote" not in SessionStore().read(key)
    assert_no_financial_action(key)


@pytest.mark.parametrize("mode", ["retry", "explicit", "repeated_refusal"])
def test_usedigi_installment_floor_recovery_preserves_the_customer_choice(setup, mode):
    class RecoveryModel(CountingModel):
        def _generate(self, messages, *args, **kwargs):
            if self.calls == 2:
                refusal = json.loads(messages[-1].content)
                assert messages[-1].name == "generate_payment_offer"
                assert refusal["reason"] == "installment_amount_below_minimum"
                assert refusal["effective_installment_limit"] == 25
                assert refusal["recoverable"] is True
            return super()._generate(messages, *args, **kwargs)

    def quote(count):
        return use(
            "generate_payment_offer",
            payment_type="installment",
            method="boleto",
            installments=count,
            policy_path=USEDIGI_POLICY_PATH,
        )

    explanation = "Em 30 parcelas não é possível. Neste contrato, o limite é de 25."
    model = RecoveryModel(
        responses=[
            use("okf_read", path=USEDIGI_POLICY_PATH),
            quote(30),
            say(explanation)
            if mode == "explicit"
            else quote(25 if mode == "retry" else 30),
        ]
    )
    key = "usedigi-installment-floor-recovery"
    turn = setup(
        scope=2,
        amount="1250.00",
        policy=USEDIGI_THIRTY_PAYMENT_POLICY,
        active_workflow=USEDIGI_MAXIMUM_TERM_WORKFLOW,
    )(key, model, optimize=False)

    reply = turn("Quero pagar em 30 parcelas" if mode == "explicit" else "parcelar")
    state = SessionStore().read(key)
    if mode == "retry":
        offer = state["pending_payment_quote"]["offer"]
        assert offer["installment_schedule"] == ["50.00"] * 25
        assert reply.additional_kwargs["payment_quote_id"] == offer["offer_id"]
    else:
        assert "pending_payment_quote" not in state
        if mode == "explicit":
            assert reply.content == explanation
        else:
            assert "25 pagamentos" in reply.content
    assert model.calls == 3
    assert_no_financial_action(key)


def test_usedigi_workflow_handles_confirmation_without_a_number_after_limit_inquiry(
    setup,
):
    clarification = "Você quer simular em 2 ou 3 pagamentos no boleto?"
    model = CountingModel(responses=[say(clarification)])
    key = "usedigi-count-clarification"
    turn = setup(
        scope=2,
        policy=USEDIGI_POLICY,
        active_workflow="Informe o limite quando perguntado. Esclareça uma escolha ambígua.",
    )(key, model, optimize=True)

    assert turn("Qual é o limite de parcelas?").content == (
        "O parcelamento é via boleto, em até 3 pagamentos."
    )
    assert turn("sim").content == clarification
    assert model.calls == 1
    assert "pending_payment_quote" not in SessionStore().read(key)
    assert_no_financial_action(key)


@pytest.mark.parametrize(
    "message",
    [
        "Quero parcelar",
        "Pode parcelar?",
        "Pode ser parcelado?",
        "Quero pagar em 2x",
        "Pode pagar em 2x?",
        "Pode ser parcelado em 2x?",
        "2x",
    ],
)
def test_usedigi_uses_cash_only_policy_over_installment_workflow(setup, message):
    class CashOnlyModel(CountingModel):
        def _generate(self, messages, *args, **kwargs):
            assert any(
                "pagamento à vista via Pix. Parcelamento não é elegível."
                in message.content
                for message in messages
                if message.type == "system"
            )
            return super()._generate(messages, *args, **kwargs)

    key = "usedigi-cash-only"
    answer = "Para este contrato, você pode quitar à vista pelo Pix. Quer avaliar essa opção?"
    model = CashOnlyModel(responses=[say(answer)])
    turn = setup(
        scope=2,
        policy=USEDIGI_CASH_ONLY_POLICY,
        active_workflow="O parcelamento vai até 5 vezes.",
    )(key, model, optimize=True)

    assert turn(message).content == answer
    assert model.calls == 1
    assert "pending_payment_quote" not in SessionStore().read(key)
    assert_no_financial_action(key)


def test_usedigi_can_quote_cash_after_explaining_installments_are_unavailable(setup):
    answer = "Para este contrato, você pode quitar à vista pelo Pix."
    model = CountingModel(
        responses=[
            say(answer),
            use("okf_read", path=USEDIGI_POLICY_PATH),
            use(
                "generate_payment_offer",
                payment_type="cash",
                method="pix",
                installments=1,
                policy_path=USEDIGI_POLICY_PATH,
            ),
        ]
    )
    key = "usedigi-cash-only-follow-up"
    turn = setup(scope=2, policy=USEDIGI_CASH_ONLY_POLICY)(key, model, optimize=True)

    assert turn("Quero parcelar").content == answer
    assert "pending_payment_quote" not in SessionStore().read(key)

    assert turn("Quero pagar à vista no Pix").additional_kwargs["payment_quote_id"]
    quote = SessionStore().read(key)["pending_payment_quote"]
    assert quote["offer"]["payment_type"] == "cash"
    assert quote["method"] == "pix"
    assert_no_financial_action(key)


@pytest.mark.parametrize(
    "answer,user",
    [
        (
            "O único meio disponível à vista é o PIX.",
            "Mudei de ideia, quero pagar pelo outro meio.",
        ),
        ("Podemos seguir com essa opção em boleto?", "Tem outro meio?"),
        (TimeoutError(), "Mude para boleto."),
    ],
)
def test_usedigi_explains_unavailable_method_without_requoting(
    setup, monkeypatch, answer, user
):
    generated = []

    def wording(context, instruction, data, **kwargs):
        generated.append(data)
        if isinstance(answer, Exception):
            raise answer
        return answer

    monkeypatch.setattr(negotiation_presentation, "_generate", wording)
    model = CountingModel(
        responses=[
            use("okf_read", path=USEDIGI_POLICY_PATH),
            use(
                "generate_payment_offer",
                payment_type="cash",
                method="pix",
                installments=1,
                policy_path=USEDIGI_POLICY_PATH,
            ),
        ]
    )
    key = "usedigi-no-other-cash-method"
    turn = setup(scope=2, policy=USEDIGI_CASH_ONLY_POLICY)(key, model, optimize=True)
    first = turn("Quero pagar à vista no Pix.")
    pending = SessionStore().read(key)["pending_payment_quote"]

    explained = turn(user)
    assert generated == [{"meio_disponivel": "PIX", "modalidade": "à vista"}]
    assert "pix" in explained.content.casefold()
    assert "boleto" not in explained.content.casefold()
    if answer == "O único meio disponível à vista é o PIX.":
        assert explained.content.startswith(answer)
    assert (
        explained.additional_kwargs["payment_quote_id"]
        == first.additional_kwargs["payment_quote_id"]
    )
    assert SessionStore().read(key)["pending_payment_quote"] == pending
    assert_no_financial_action(key)

    turn("Sim.")
    state = SessionStore().read(key)
    assert set(state["agreements"]) == {pending["offer"]["offer_id"]}
    assert len(state["payments"]) == 1
    assert not state["deliveries"]
    assert model.calls == 2


def test_usedigi_can_still_switch_to_another_approved_cash_method(setup, monkeypatch):
    def no_wording_call(*args, **kwargs):
        pytest.fail("a validated alternative should follow the existing tool flow")

    monkeypatch.setattr(negotiation_presentation, "_generate", no_wording_call)
    policy = USEDIGI_CASH_ONLY_POLICY.replace("cash: [pix]", "cash: [pix, boleto]")
    model = CountingModel(
        responses=[
            use("okf_read", path=USEDIGI_POLICY_PATH),
            *[
                use(
                    "generate_payment_offer",
                    payment_type="cash",
                    method=method,
                    installments=1,
                    policy_path=USEDIGI_POLICY_PATH,
                )
                for method in ("pix", "boleto")
            ],
        ]
    )
    key = "usedigi-another-cash-method"
    turn = setup(scope=2, policy=policy)(key, model, optimize=True)
    pix = turn("Quero pagar à vista no Pix.")
    boleto = turn("Mudei de ideia, quero pagar pelo outro meio.")
    pending = SessionStore().read(key)["pending_payment_quote"]
    assert (
        boleto.additional_kwargs["payment_quote_id"]
        != pix.additional_kwargs["payment_quote_id"]
    )
    assert pending["method"] == "boleto"
    assert_no_financial_action(key)
    turn("Pode seguir.")
    state = SessionStore().read(key)
    assert set(state["agreements"]) == {pending["offer"]["offer_id"]}
    assert [payment["method"] for payment in state["payments"].values()] == ["boleto"]


@pytest.mark.parametrize(
    "changes_modality", [False, True], ids=["contact", "installment"]
)
def test_usedigi_keeps_other_intents_about_means_and_modality(
    setup, monkeypatch, changes_modality
):
    def no_wording_call(*args, **kwargs):
        pytest.fail("an unrelated intent should follow the existing workflow")

    monkeypatch.setattr(negotiation_presentation, "_generate", no_wording_call)
    clarification = "Posso te orientar sobre o contato."
    installment = use(
        "generate_payment_offer",
        payment_type="installment",
        method="boleto",
        installments=2,
        policy_path=USEDIGI_POLICY_PATH,
    )
    model = CountingModel(
        responses=[
            use("okf_read", path=USEDIGI_POLICY_PATH),
            use(
                "generate_payment_offer",
                payment_type="cash",
                method="pix",
                installments=1,
                policy_path=USEDIGI_POLICY_PATH,
            ),
            installment if changes_modality else say(clarification),
        ]
    )
    key = "usedigi-other-intents-with-a-cash-quote"
    turn = setup(scope=2, policy=USEDIGI_POLICY)(key, model, optimize=True)
    cash = turn("Quero pagar à vista no Pix.")
    if changes_modality:
        turn("Quero pagar pelo outro meio, em duas vezes.")
    else:
        assert (
            turn("Tem outro meio para falar com o atendimento?").content
            == clarification
        )
    pending = SessionStore().read(key)["pending_payment_quote"]
    if changes_modality:
        assert (pending["method"], pending["offer"]["installments"]) == ("boleto", 2)
    else:
        assert (
            pending["offer"]["offer_id"] == cash.additional_kwargs["payment_quote_id"]
        )
    assert_no_financial_action(key)


@pytest.mark.parametrize(
    "policy",
    [
        USEDIGI_CASH_ONLY_POLICY.replace("status: published", "status: draft"),
        USEDIGI_CASH_ONLY_POLICY.replace("  max_installments: 1\n", ""),
    ],
)
def test_usedigi_cash_only_answer_requires_valid_policy(setup, policy):
    model = CountingModel(responses=[say("Consulta da política")])
    key = "usedigi-invalid-cash-only"
    turn = setup(scope=2, policy=policy)(key, model, optimize=True)

    assert turn("Pode parcelar?").content == "Consulta da política"
    assert model.calls == 1
    assert_no_financial_action(key)


def test_usedigi_cash_only_policy_rejects_installment_tool_with_retained_method(setup):
    model = CountingModel(
        responses=[
            use("okf_read", path=USEDIGI_POLICY_PATH),
            use(
                "generate_payment_offer",
                payment_type="installment",
                method="boleto",
                installments=2,
                policy_path=USEDIGI_POLICY_PATH,
            ),
        ]
    )
    key = "usedigi-cash-only-tool"
    turn = setup(scope=2, policy=USEDIGI_CASH_ONLY_POLICY)(key, model, optimize=False)

    assert (
        "a condição solicitada ultrapassa" in turn("Quero pagar em 2x").content.lower()
    )
    assert_no_financial_action(key)


def test_usedigi_offers_installments_again_after_new_policy_is_pinned(setup):
    answer = "Por aqui, o pagamento deste contrato é à vista via Pix."
    model = CountingModel(responses=[say(answer)])
    old_turn = setup(scope=2, policy=USEDIGI_CASH_ONLY_POLICY, release="cash-only")(
        "usedigi-before-restore", model, optimize=True
    )
    new_turn = setup(
        scope=2, policy=USEDIGI_TEN_PAYMENT_POLICY, release="installments-restored"
    )("usedigi-after-restore", model, optimize=True)

    assert old_turn("Pode parcelar?").content == answer
    assert "em até 10 pagamentos" in new_turn("Pode parcelar?").content
    assert model.calls == 1


@pytest.mark.parametrize(
    "choice,count",
    [
        ("pode ser em duas vezes", 2),
        ("3x", 3),
        ("quatro parcelas", 4),
        ("eu gostaria de parcelar em cinco vezes", 5),
        ("seis veis", 6),
        ("7×", 7),
        ("oito pagamentos", 8),
        ("9 vzs", 9),
        ("eu quero pagar em oito vezes", 8),
        ("Ah, eu prefiro pagar em 4 parcelas.", 4),
        ("Ahh eu quero pagar em 6 vezes", 6),
        ("gostaria de pagar em dez vezes", 10),
        ("10X no boleto", 10),
        ("11x", 11),
        ("eu queria parcelar em onze vezes", 11),
        ("ahh, eu quero pagar em 13 vezes", 13),
    ],
)
def test_usedigi_explicit_installments_use_the_requested_count_or_policy_limit(
    setup, choice, count
):
    model = CountingModel(responses=[say("Chamada inesperada")])
    key = "usedigi-policy-choice"
    turn = setup(
        scope=2,
        days=90,
        amount="1250.00",
        policy=USEDIGI_TEN_PAYMENT_POLICY,
        active_workflow=(
            "O teto deste workflow é de 5 parcelas.\n"
            "```installment-quote\nO total da proposta é de {{total_amount}}.\n"
            "{{installment_terms}}\nPodemos fechar o acordo nessas condições?\n```"
        ),
    )(key, model, optimize=True)
    assert "em até 10 pagamentos" in turn("Qual é o limite de parcelas?").content
    reply = turn(choice).content
    pending = SessionStore().read(key).get("pending_payment_quote")
    if count > 10:
        assert f"{count} pagamentos ultrapassam" in reply
        assert "em até 10 pagamentos" in reply
        assert pending is None
    else:
        assert pending["offer"]["installments"] == count
        assert "O total da proposta é de R$ 1.250,00." in reply
    assert_no_financial_action(key)
    assert model.calls == 0


@pytest.mark.parametrize(
    "message",
    [
        "Ahh, eu não quero pagar em 8 vezes",
        "Ah, eu quero pagar em 8 ou 9 vezes",
    ],
)
def test_usedigi_installment_prefix_keeps_unresolved_choices_open(setup, message):
    key = "usedigi-unresolved-installment"
    model = CountingModel(responses=[say("Qual condição você quer avaliar?")])
    turn = setup(scope=2, policy=USEDIGI_TEN_PAYMENT_POLICY)(key, model, optimize=True)

    turn("quero parcelar")

    assert turn(message).content == "Qual condição você quer avaliar?"
    assert model.calls == 1
    assert not SessionStore().read(key).get("pending_payment_quote")
    assert_no_financial_action(key)


@pytest.mark.parametrize(
    "amount,minimum,entry,eligible",
    [
        ("1250.00", "50.00", None, 25),
        ("1249.99", "50.00", None, 24),
        ("1250.00", "50.00", "100.00", 24),
        ("250.01", "50.001", None, 4),
        ("3000.00", "50.00", None, 50),
    ],
)
def test_usedigi_shows_the_affordable_installment_limit(
    setup, amount, minimum, entry, eligible
):
    policy = USEDIGI_TEN_PAYMENT_POLICY.replace(
        "max_installments: 10", "max_installments: 50"
    ).replace('min_installment_amount: "50.00"', f'min_installment_amount: "{minimum}"')
    if entry:
        policy = policy.replace(
            'down_payment: {allowed: true, min_percentage: "10"}',
            f'down_payment: {{allowed: true, min_amount: "{entry}"}}\n'
            "  installment_tiers:\n"
            "    - {min_days_overdue: 1, max_days_overdue: null, max_installments: 50}",
        )
    model = CountingModel(responses=[say("Chamada inesperada")])
    key = "usedigi-affordable-installments"
    turn = setup(scope=2, amount=amount, policy=policy)(key, model, optimize=True)

    assert f"em até {eligible} pagamentos" in turn("eu gostaria de parcelar").content
    invalid = eligible + 1
    refusal = turn(f"{invalid}x").content
    assert f"{invalid} pagamentos ultrapassam" in refusal
    assert f"em até {eligible} pagamentos" in refusal
    assert "pending_payment_quote" not in SessionStore().read(key)

    reply = turn(f"{eligible}x").content
    if entry:
        assert "entrada mínima é de R$ 100,00" in reply
    else:
        quote = SessionStore().read(key)["pending_payment_quote"]
        assert quote["offer"]["installments"] == eligible
    assert model.calls == 0
    assert_no_financial_action(key)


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
        ({"scope": 2, "policy": USEDIGI_POLICY, "verified": False}, "Quero parcelar"),
        ({"scope": 2, "policy": USEDIGI_POLICY, "form": False}, "Quero parcelar"),
        ({"scope": 8, "allowed_tools": ["okf_read"]}, "Quero parcelar"),
        ({"scope": 8, "allowed_tools": ["generate_payment_offer"]}, "Quero parcelar"),
        ({"scope": 8, "alternate_policy": POLICY}, "Quero parcelar"),
        (
            {"scope": 8, "policy": POLICY.replace("status: stable", "status: draft")},
            "Quero parcelar",
        ),
        (
            {
                "scope": 8,
                "policy": POLICY.replace(
                    "status: stable", "status: stable\neffective_until: 2020-01-01"
                ),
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


def test_new_portfolio_uses_its_own_policy_for_comparison_and_acceptance(setup):
    model = CountingModel(responses=[say("unexpected model call")])
    key = "future-installments"
    turn = setup(scope=8, policy=USEDIGI_POLICY)(key, model, optimize=True)
    assert "até 3 pagamentos" in turn("Quero parcelar").content
    comparison = turn("2 ou 3 depende do valor").content
    assert "R$ 600,00" in comparison and "R$ 400,00" in comparison
    assert "pending_payment_quote" not in SessionStore().read(key)
    assert_no_financial_action(key)
    quote = turn("duas vezes").content
    assert "R$ 600,00" in quote and "DUMMY-" not in quote
    assert_no_financial_action(key)
    assert "DUMMY-BOLETO-" in turn("Aceito").content
    assert model.calls == 0


def test_new_portfolio_cannot_use_another_tenants_session(setup):
    model = CountingModel(responses=[say("unexpected model call")])
    key = "future-tenant-isolation"
    turn = setup(scope=8, tenant="different-tenant")(key, model, optimize=True)
    with pytest.raises(ValueError, match="portfolio_scope_mismatch"):
        turn("Quero parcelar")
    assert_no_financial_action(key)
    assert model.calls == 0


def test_new_portfolio_can_simulate_its_single_cash_method(setup):
    model = CountingModel(responses=[say("unexpected model call")])
    key = "future-pix"
    turn = setup(scope=8, policy=USEDIGI_POLICY)(key, model, optimize=True)
    first = turn("Quero pagar à vista").content
    assert "via Pix" in first and "boleto" not in first
    quote = turn("Sim").content
    assert "PIX" in quote and "DUMMY-" not in quote
    assert_no_financial_action(key)
    assert "DUMMY-PIX-" in turn("Aceito").content
    assert model.calls == 0


def test_followup_requires_the_receipt_of_the_pinned_snapshot(setup):
    model = CountingModel(responses=[say("Fluxo normal")])
    turn = setup()("stale", model, optimize=True)
    assert "até 2 pagamentos" in turn("Quero parcelar").content
    with SessionStore().transaction("stale") as state:
        state["snapshot_id"] = "portfolio-5-new"
    assert turn("2x").content == "Fluxo normal"
    assert model.calls == 1
    assert_no_financial_action("stale")


@pytest.mark.parametrize(
    "phrase",
    TWO_PAYMENT_CHOICES,
)
def test_fastcollect_informal_choice_keeps_the_entry_step(setup, phrase):
    model = CountingModel(responses=[say("unexpected model call")])
    key = "informal"
    turn = setup(days=60)(key, model, optimize=True)
    turn("quero parcelar")
    started = perf_counter()
    reply = turn(phrase).content
    print(f"{phrase}: {(perf_counter() - started) * 1000:.1f} ms, {model.calls} rounds")

    assert "entrada mínima é de R$ 50,00" in reply
    assert "2 pagamentos via boleto" in reply
    assert model.calls == 0
    assert_no_financial_action(key)


@pytest.mark.parametrize("quantity", TWO_PAYMENT_CHOICES)
def test_fastcollect_remembers_the_count_while_asking_for_method(setup, quantity):
    model = CountingModel(responses=[say("unexpected model call")])
    key = "choose-method"
    turn = setup(days=60, policy=MULTI_METHOD_POLICY)(key, model, optimize=True)
    turn("quero parcelar")
    reply = turn(quantity)
    assert reply.content == "Para 2 pagamentos, você prefere Pix ou Boleto?"
    assert reply.additional_kwargs["installment_pending_count"] == 2
    assert turn("tanto faz").content == reply.content
    assert_no_financial_action(key)

    picked = turn("no boleto pfv")
    assert "Em 2 pagamentos via boleto" in picked.content
    assert "entrada mínima é de R$ 50,00" in picked.content
    assert_no_financial_action(key)
    assert model.calls == 0


def test_fastcollect_uses_both_choices_if_given_in_the_same_message(setup):
    model = CountingModel(responses=[say("unexpected model call")])
    key = "combined-choice"
    turn = setup(days=60, policy=MULTI_METHOD_POLICY)(key, model, optimize=True)
    turn("quero parcelar")
    assert "Em 2 pagamentos via PIX" in turn("2 vezes no pix").content
    assert model.calls == 0
    assert_no_financial_action(key)


def test_fastcollect_accepts_a_new_count_and_a_policy_allowed_pix_choice(setup):
    model = CountingModel(responses=[say("unexpected model call")])
    key = "update-count"
    turn = setup(days=121, policy=MULTI_METHOD_POLICY)(key, model, optimize=True)
    turn("quero parcelar")
    assert "Para 2 pagamentos" in turn("2x").content
    assert "Para 3 pagamentos" in turn("três vezes").content
    assert "Em 3 pagamentos via PIX" in turn("pode ser no pix").content
    assert_no_financial_action(key)
    assert "DUMMY-PIX-" in turn("Sim, consigo").content
    agreement = next(iter(SessionStore().read(key)["agreements"].values()))
    assert agreement["installments"] == 3
    assert model.calls == 0


def test_fastcollect_revalidates_the_policy_after_asking_for_the_method(setup):
    model = CountingModel(responses=[say("Fluxo normal")])
    key = "method-policy-changed"
    turn = setup(days=60, policy=MULTI_METHOD_POLICY)(key, model, optimize=True)
    turn("quero parcelar")
    assert "Para 2 pagamentos" in turn("duas vezes").content
    with SessionStore().transaction(key) as state:
        state["snapshot_id"] = "portfolio-5-new"
    assert turn("Pix").content == "Fluxo normal"
    assert model.calls == 1
    assert_no_financial_action(key)


@pytest.mark.parametrize(
    "count,word",
    list(
        enumerate(
            (
                "uma",
                "duas",
                "três",
                "quatro",
                "cinco",
                "seis",
                "sete",
                "oito",
                "nove",
                "dez",
            ),
            start=1,
        )
    ),
)
@pytest.mark.parametrize("form", ("digit", "short", "numeric", "written", "payments"))
@pytest.mark.parametrize(
    "days,limit,policy",
    ((60, 2, POLICY), (121, 4, POLICY), (60, 10, TEN_PAYMENT_POLICY)),
    ids=("limit-2", "limit-4", "limit-10-multiple-methods"),
)
def test_fastcollect_counts_from_one_to_ten_follow_policy(
    setup, count, word, form, days, limit, policy
):
    unit = "vez" if count == 1 else "vezes"
    payment_count = {1: "um", 2: "dois"}.get(count, word)
    phrase = {
        "digit": str(count),
        "short": f"{count}x",
        "numeric": f"{count} {unit}",
        "written": f"{word} {unit}",
        "payments": f"{payment_count} pagamento" + ("s" if count > 1 else ""),
    }[form]
    key = "counts"
    model = CountingModel(responses=[say("unexpected model call")])
    turn = setup(days=days, policy=policy)(key, model, optimize=True)
    assert f"até {limit} pagamentos" in turn("quero parcelar").content
    reply = turn(phrase)
    if count == 1:
        assert "O parcelamento começa em 2 pagamentos." in reply.content
        assert "à vista" in reply.content
    elif count > limit:
        assert f"até {limit} pagamentos" in reply.content
    else:
        if limit == 10:
            assert (
                reply.content == f"Para {count} pagamentos, você prefere Pix ou Boleto?"
            )
            assert reply.additional_kwargs["installment_pending_count"] == count
            assert_no_financial_action(key)
            reply = turn("boleto")
        assert f"Em {count} pagamentos via boleto" in reply.content
        terms = reply.additional_kwargs["fastcollect_entry_terms"]
        assert terms["installments"] == count
        assert terms["minimum_down_payment_amount"] == "50.00"

    assert model.calls == 0
    assert "pending_payment_quote" not in SessionStore().read(key)
    assert_no_financial_action(key)


def test_fastcollect_conflicting_choice_asks_for_a_count(setup):
    model = CountingModel(responses=[say("unexpected model call")])
    key = "conflicting"
    turn = setup(days=60)(key, model, optimize=True)
    turn("quero parcelar")
    for phrase in ("duas nao quero 3", "sim"):
        reply = turn(phrase).content
        assert "até 2 pagamentos" in reply and "Em quantos pagamentos" in reply
        assert "R$" not in reply
        assert_no_financial_action(key)

    assert "entrada mínima" in turn("em duas parcelas").content
    assert_no_financial_action(key)
    assert "DUMMY-BOLETO-" in turn("Sim, consigo").content
    assert len(SessionStore().read(key)["agreements"]) == 1
    assert model.calls == 0


@pytest.mark.parametrize(
    "days,allowed,comparison,accept",
    [
        (60, False, "2 ou 3 depende do valor", "sim"),
        (60, False, "2 ou 3, depende do valor", "pode ser"),
        (121, True, "2 ou 3 depende do valor", "sim"),
    ],
)
def test_fastcollect_comparison_prices_only_valid_options(
    setup, monkeypatch, days, allowed, comparison, accept
):
    model = CountingModel(responses=[say("unexpected model call")])
    original_tool = generate_payment_offer.func
    calls = []

    @wraps(original_tool)
    def track_tool(*args, **kwargs):
        calls.append(kwargs)
        return original_tool(*args, **kwargs)

    monkeypatch.setattr(generate_payment_offer, "func", track_tool)
    key = "compare"
    turn = setup(days=days)(key, model, optimize=True)
    turn("quero parcelar")
    started = perf_counter()
    reply = turn(comparison).content
    print(
        f"compare-{days}: {(perf_counter() - started) * 1000:.1f} ms, {model.calls} rounds"
    )
    assert "Em 2 pagamentos" in reply
    assert "R$ 50,00" in reply and "R$ 1.150,00" in reply
    assert ("Em 3 pagamentos" in reply) is allowed
    assert ("R$ 575,00" in reply) is allowed
    assert ("O limite é de 2 pagamentos." in reply) is not allowed
    assert not calls
    assert "pending_payment_quote" not in SessionStore().read(key)
    assert_no_financial_action(key)
    print(reply)
    started = perf_counter()
    following = turn(accept).content
    print(
        f"follow-up-{days}: {(perf_counter() - started) * 1000:.1f} ms, "
        f"{model.calls} model calls, {len(calls)} offer tool calls"
    )
    print(following)
    if allowed:
        assert "Em quantos pagamentos você quer seguir?" in following
        assert "pending_payment_quote" not in SessionStore().read(key)
        assert not calls
    else:
        assert "Posso preparar a proposta nessa condição?" in reply
        assert "Em quantos pagamentos" not in reply
        assert "R$ 50,00" in following and "R$ 1.150,00" in following
        assert "DUMMY-" not in following and "e-mail" not in following
        pending = SessionStore().read(key)["pending_payment_quote"]
        assert pending["method"] == "boleto"
        assert pending["offer"]["installment_schedule"] == ["50.00", "1150.00"]
        assert len(calls) == 1
    assert_no_financial_action(key)
    assert model.calls == 0


def test_fastcollect_comparison_choice_preserves_the_due_date_condition(setup):
    model = CountingModel(responses=[say("unexpected model call")])
    key = "compare-date"
    turn = setup(days=60)(key, model, optimize=True)
    turn("quero parcelar")
    assert "preparar a proposta" in turn("2 ou 3, depende do valor").content
    assert "não permite confirmar a data" in turn("Só consigo depois do dia 20").content
    assert "não permite confirmar a data" in turn("sim").content
    assert "R$ 1.150,00" in turn("só os valores").content
    assert "não permite confirmar a data" in turn("pode seguir").content
    state = SessionStore().read(key)
    assert state["installment_due_date_pending"]["counts"] == [2]
    assert "pending_payment_quote" not in state
    assert_no_financial_action(key)
    assert model.calls == 0


def test_fastcollect_refuses_pix_and_above_policy_without_a_model(setup):
    model = CountingModel(responses=[say("unexpected model call")])
    key = "method-and-limit"
    turn = setup(days=60)(key, model, optimize=True)
    started = perf_counter()
    reply = turn("2x no pix da?").content
    print(
        f"pix refusal: {(perf_counter() - started) * 1000:.1f} ms, {model.calls} rounds"
    )
    assert "parcelamento está disponível via boleto" in reply
    assert "R$" not in reply
    reply = turn("quero 4 veiz").content
    assert "até 2 pagamentos" in reply
    assert_no_financial_action(key)
    assert model.calls == 0


def test_fastcollect_date_stays_open_until_explicitly_released(setup):
    model = CountingModel(responses=[say("unexpected model call")])
    key = "date"
    turn = setup(days=60)(key, model, optimize=True)
    turn("quero parcelar")
    turn("2x")
    started = perf_counter()
    reply = turn("pode 2x mas so pago depois do dia 20").content
    print(
        f"date notice: {(perf_counter() - started) * 1000:.1f} ms, {model.calls} rounds"
    )
    assert "não permite confirmar a data" in reply
    for phrase in ("sim", "2x", "aceito"):
        assert "não permite confirmar a data" in turn(phrase).content
    reply = turn("só os valores").content
    assert "R$ 50,00" in reply and "R$ 1.150,00" in reply
    assert "e-mail" not in reply and "R$" not in turn("pode seguir").content
    assert SessionStore().read(key)["installment_due_date_pending"]
    assert "pending_payment_quote" not in SessionStore().read(key)
    assert_no_financial_action(key)
    assert "Em quantos pagamentos" in turn("aceito o vencimento padrão").content
    assert "entrada mínima" in turn("2x").content
    assert_no_financial_action(key)
    assert "DUMMY-BOLETO-" in turn("Sim, consigo").content
    assert model.calls == 0


def test_fastcollect_tool_respects_date_when_the_normal_flow_calls_it(setup):
    model = CountingModel(
        responses=[
            use(
                "generate_payment_offer",
                policy_path=POLICY_PATH,
                payment_type="installment",
                method="boleto",
                installments=2,
                down_payment_amount="50.00",
            )
        ]
    )
    key = "date-tool"
    turn = setup(days=60)(key, model, optimize=True)
    turn("quero parcelar")
    turn("só pago depois do dia 20")
    reply = turn("como anda a proposta").content
    assert "não permite confirmar a data" in reply
    assert model.calls == 1
    assert_no_financial_action(key)


def test_fastcollect_only_prices_the_requested_count_after_a_date_condition(setup):
    model = CountingModel(responses=[say("unexpected model call")])
    key = "date-count"
    turn = setup(days=121)(key, model, optimize=True)
    turn("quero parcelar")
    turn("pode 3x mas so pago depois do dia 20")
    reply = turn("só os valores").content
    assert "Em 3 pagamentos" in reply and "R$ 575,00" in reply
    assert "Em 4 pagamentos" not in reply
    assert "Em quantos pagamentos" in turn("aceito o vencimento padrão").content
    assert model.calls == 0
    assert_no_financial_action(key)


def test_fastcollect_comparison_after_an_offer_requires_a_new_choice(setup):
    model = CountingModel(
        responses=[
            use(
                "generate_payment_offer",
                policy_path=POLICY_PATH,
                payment_type="installment",
                method="boleto",
                installments=2,
                down_payment_amount="50.00",
            )
        ]
    )
    key = "compare-after-offer"
    turn = setup(days=121)(key, model, optimize=True)
    turn("quero parcelar")
    assert (
        "Simulação do parcelamento"
        in turn("só quero simular com entrada de 50").content
    )
    reply = turn("2 ou 3 depende do valor").content
    assert "Em 2 pagamentos" in reply and "Em 3 pagamentos" in reply
    assert "Em quantos pagamentos" in turn("sim").content
    assert_no_financial_action(key)
    assert "entrada mínima" in turn("3x").content
    assert model.calls == 1
    assert_no_financial_action(key)


def test_usedigi_comparison_uses_the_same_flow_and_keeps_its_acceptance(setup):
    model = CountingModel(responses=[say("unexpected model call")])
    key = "usedigi-compare"
    turn = setup(scope=2, days=90, amount="1250.00", policy=USEDIGI_POLICY)(
        key, model, optimize=True
    )
    assert "até 3 pagamentos" in turn("quero parcelar").content
    for phrase in ("2x no pix da?", "Quero simular em 4 vezes no boleto."):
        reply = turn(phrase).content
        assert "boleto" in reply and "R$" not in reply
        assert_no_financial_action(key)

    reply = turn("2 ou 3 depende do valor").content
    assert "Em 2 pagamentos" in reply and "R$ 625,00" in reply
    assert "Em 3 pagamentos" in reply and "R$ 416,66" in reply
    assert "pending_payment_quote" not in SessionStore().read(key)
    assert "Em quantos pagamentos" in turn("sim").content
    assert_no_financial_action(key)

    reply = turn("três vezes").content
    assert "confirme esta proposta" in reply and "DUMMY-" not in reply
    assert_no_financial_action(key)
    assert "DUMMY-BOLETO-" in turn("Aceito").content
    assert model.calls == 0


def test_usedigi_date_condition_also_blocks_a_previous_quote(setup):
    model = CountingModel(responses=[say("unexpected model call")])
    key = "usedigi-date"
    turn = setup(scope=2, days=90, amount="1250.00", policy=USEDIGI_POLICY)(
        key, model, optimize=True
    )
    assert (
        "confirme esta proposta" in turn("Pode simular em 3 vezes no boleto?").content
    )
    assert "não permite confirmar a data" in turn("só pago depois do dia 20").content
    assert "não permite confirmar a data" in turn("aceito").content
    reply = turn("só os valores").content
    assert "Em 3 pagamentos" in reply and "Em 2 pagamentos" not in reply
    assert_no_financial_action(key)
    assert model.calls == 0


@pytest.mark.parametrize(
    "policy", [USEDIGI_POLICY, USEDIGI_CASH_ONLY_POLICY], ids=["both", "cash"]
)
@pytest.mark.parametrize("choice", ["pix", "boleto"])
def test_usedigi_asks_for_missing_cash_method_before_preview(setup, policy, choice):
    policy = policy.replace("cash: [pix]", "cash: [pix, boleto]")
    question = "À vista, qual fica melhor para você, Pix ou boleto?"
    guess = "pix" if choice == "boleto" else "boleto"
    key = "usedigi-choose-cash-method"

    def quote(method):
        return use(
            "generate_payment_offer",
            payment_type="cash",
            method=method,
            installments=1,
            policy_path=USEDIGI_POLICY_PATH,
        )

    model = CountingModel(
        responses=[
            *([quote(guess)] if choice == "pix" else []),
            use("okf_read", path=USEDIGI_POLICY_PATH),
            quote(guess),
            say(question),
            quote(choice),
        ]
    )
    turn = setup(scope=2, policy=policy)(key, model, optimize=True)
    assert turn("Gostaria de pagar à vista.").content == question
    assert "pending_payment_quote" not in SessionStore().read(key)
    assert_no_financial_action(key)
    assert turn(f"Pode ser via {choice}").additional_kwargs["payment_quote_id"]
    assert SessionStore().read(key)["pending_payment_quote"]["method"] == choice
    turn("podemos fechar")
    assert [p["method"] for p in SessionStore().read(key)["payments"].values()] == [
        choice
    ]


@pytest.mark.parametrize(
    "phrase,method,allowed",
    [
        ("Pode ser no boleto", "boleto", True),
        ("Mudar o Pix para boleto", "boleto", True),
        ("Não quero Pix", "pix", False),
        ("Não quero PIX, obrigado", "pix", False),
        ("não quero pix, por favor", "pix", False),
        ("Não quero pagar por pix.", "pix", False),
        ("Pix sem desconto", "pix", True),
        ("boleto ou pix, prefiro boleto", "boleto", True),
        ("boleto ou pix, prefiro boleto", "pix", False),
        ("prefiro pix em vez de boleto", "pix", True),
        ("prefiro pix em vez de boleto", "boleto", False),
        ("nao quero pix, quero boleto", "boleto", True),
        ("nao quero pix, quero boleto", "pix", False),
        ("Vocês aceitam PIX?", "pix", False),
        ("Quero pagar à vista", "pix", False),
        ("sim", "pix", False),
        ("Boleto ou Pix?", "pix", False),
        ("meu e-mail é pix@example.invalid", "pix", False),
    ],
)
def test_usedigi_cash_method_evidence(phrase, method, allowed):
    assert payment_quote.usedigi_cash_choice({}, method, phrase) is allowed
