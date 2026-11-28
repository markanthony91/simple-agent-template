"""Local managed-graph journeys with real scoped OKF and sandbox payment tools."""

import copy
import json
import socket
from uuid import uuid4

from langchain_core.language_models.fake_chat_models import GenericFakeChatModel
from langchain_core.messages import AIMessage, HumanMessage, ToolMessage
from langgraph.checkpoint.memory import InMemorySaver

from simple_agent import llm_fallback, managed_graph
from simple_agent.negotiation_continuation import MARKER
from simple_agent.services.session_store import SessionStore
from simple_agent.services.simulator_store import DEFAULT_FIXTURE, SimulatorStore


class ScriptedModel(GenericFakeChatModel):
    model_name: str = "local-journey"

    def bind_tools(self, tools, **kwargs):
        return self


def say(text):
    return AIMessage(content=text, response_metadata={"finish_reason": "stop"})


def use(name, **args):
    return AIMessage(
        content="",
        tool_calls=[{"id": uuid4().hex, "name": name, "args": args}],
        response_metadata={"finish_reason": "tool_calls"},
    )


def test_interleaved_faq_resume_and_policy_payment(isolated, monkeypatch):
    def reject_network(*args, **kwargs):
        raise AssertionError("This journey must stay local")

    monkeypatch.setattr(socket.socket, "connect", reject_network)
    monkeypatch.setenv("SESSION_BACKEND", "sqlite")
    monkeypatch.setenv("OSS_RUNTIME_WORKER_ONLY", "false")
    for name in (
        "PORTFOLIO_OKF_SERVICE_URL",
        "PORTFOLIO_OKF_SERVICE_TOKEN",
    ):
        monkeypatch.delenv(name, raising=False)
    # Both institutions exist in the same bundle, so a wrong scope can leak content.
    branches = {
        71: "COMPANIES/lab/INSTITUTIONS/alfa/cartao_de_credito",
        72: "COMPANIES/lab/INSTITUTIONS/beta/cartao_de_credito",
    }
    files = {"index.md": "# Laboratório"}
    for scope, institution, weekday in [(71, "Alfa", "segunda"), (72, "Beta", "sexta")]:
        SimulatorStore.for_portfolio(scope).save(
            {**DEFAULT_FIXTURE, "company": "lab", "institution": institution}
        )
        files[f"{branches[scope]}/faq.md"] = (
            f"---\ntype: Knowledge\n---\n# Plantão\nO plantão funciona na {weekday}."
        )
    policy = f"{branches[71]}/politica.md"
    files[policy] = """---
type: Policy
status: published
institution: Alfa
product: cartao_de_credito
negotiation:
  max_installments: 1
  max_discount_percentage: "0"
  offer_discount_percentage: "0"
  payment_types: [cash]
payment:
  methods: [pix]
  methods_by_payment_type: {cash: [pix]}
  delivery_channels: [email]
---
# Condição sintética
Pagamento à vista por PIX.
"""
    isolated.import_bundle("synthetic-portfolios", "0.2", files)
    graph = copy.copy(managed_graph.graph)
    graph.checkpointer = InMemorySaver()

    def turn(scope, question, *script):
        model = ScriptedModel(messages=iter(script))
        monkeypatch.setattr(llm_fallback, "create_llm", lambda *args: model)
        thread = f"journey-{scope}"
        request = HumanMessage(content=question, id=uuid4().hex)
        messages = graph.invoke(
            {"messages": [request]},
            {"configurable": {"thread_id": thread}},
            context={
                "portfolio_context": {"scope_id": scope, "tenant_id": f"lab-{scope}"}
            },
        )["messages"]
        position = next(i for i, m in enumerate(messages) if m.id == request.id)
        current = messages[position + 1 :]
        return current, [m for m in current if isinstance(m, ToolMessage)]

    for scope, weekday, other in [(71, "segunda", 72), (72, "sexta", 71)]:
        visible, tools = turn(
            scope,
            "Quando é o plantão?",
            use("okf_search", query="plantão"),
            use("okf_read", path=f"{branches[scope]}/faq.md"),
            say(f"O plantão é na {weekday}."),
        )
        assert [t.name for t in tools] == ["okf_search", "okf_read"]
        assert branches[scope] + "/faq.md" in tools[0].content
        assert branches[other] not in tools[0].content
        assert f"funciona na {weekday}" in tools[1].content
        assert weekday in visible[-1].content

    # Even an explicit acceptance with no preceding quote cannot reach the model or the issuer.
    no_quote, no_tools = turn(71, [{"type": "text", "text": "Confirmo o acordo."}])
    assert not no_tools and no_quote[-1].additional_kwargs["payment_quote_refused"]
    assert "simulação válida" in no_quote[-1].content
    assert not SessionStore().read("journey-71")["agreements"]

    _, denied = turn(
        72,
        "Posso consultar a outra instituição?",
        use("okf_read", path=policy),
        say("Essa instituição fica fora do atendimento desta carteira."),
    )
    assert json.loads(denied[0].content)["error_type"] == "PermissionError"

    _, identity = turn(
        71,
        "Sou João da Silva, CPF de teste 12345678900.",
        use("verify_and_get_customer", cpf="12345678900", full_name="João da Silva"),
        say("Identidade confirmada."),
    )
    assert json.loads(identity[0].content)["verified"] is True

    payment_args = dict(
        payment_type="cash", method="pix", installments=1, policy_path=policy
    )
    _, refused = turn(
        71,
        "Quero pagar em quatro parcelas.",
        use("okf_read", path=policy),
        use(
            "generate_payment_offer",
            payment_type="installment",
            method="boleto",
            installments=4,
            policy_path=policy,
        ),
    )
    refusal = json.loads(refused[-1].content)
    assert not refusal["created"] and refusal["reason"] == "policy_terms_exceeded"
    assert not SessionStore().read("journey-71")["agreements"]

    refused_acceptance, no_tools = turn(71, "Aceito.")
    assert (
        not no_tools
        and refused_acceptance[-1].additional_kwargs["payment_quote_refused"]
    )
    assert "simulação válida" in refused_acceptance[-1].content
    assert not SessionStore().read("journey-71")["agreements"]

    resumed, tool_messages = turn(
        71,
        "Confirmo o pagamento à vista por PIX.",
        say(
            "Vou verificar internamente se consigo uma condição especial para pagamento à vista hoje."
        ),
        use("okf_read", path=policy),
        use("generate_payment_offer", **payment_args),
    )
    assert sum(m.additional_kwargs.get(MARKER) is True for m in resumed) == 1
    assert [m.name for m in tool_messages] == ["okf_read", "generate_payment_offer"]
    preview = json.loads(tool_messages[1].content)
    assert preview["simulated"] and not preview["created"]
    assert (
        resumed[-1].additional_kwargs["payment_quote_id"]
        == preview["offer"]["offer_id"]
    )
    state = SessionStore().read("journey-71")
    assert not any(state[k] for k in ("offers", "agreements", "payments", "deliveries"))
    # No scripted model output. Only the backend can issue this call after consent.
    confirmed, confirmation_tools = turn(
        71,
        [{"type": "text", "text": "Confirmo"}, {"type": "text", "text": "o acordo."}],
    )
    assert len(confirmation_tools) == 1
    result = json.loads(confirmation_tools[0].content)
    assert result["created"], result
    assert result["agreement"]["is_simulation"]
    code = result["payment"]["payment_code"]
    assert code.startswith("DUMMY-PIX-") and code in confirmed[-1].content
    assert (
        result["offer"]["negotiated_amount"]
        == DEFAULT_FIXTURE["debt"]["current_amount"]
    )
    assert result["offer"]["discount_percentage"] == "0"
    for scope, expected in [(71, 1), (72, 0)]:
        state = SessionStore().read(f"journey-{scope}")
        assert [len(state[k]) for k in ("offers", "agreements", "payments")] == [
            expected
        ] * 3
        assert not state["deliveries"]
        assert (policy in state["receipts"]) == (scope == 71)
