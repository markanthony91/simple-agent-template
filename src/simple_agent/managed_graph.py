from __future__ import annotations


from langchain.agents import create_agent
from langchain.agents.middleware import ModelRequest, dynamic_prompt

from simple_agent.graph import calculator, utc_now
from simple_agent.prompt_loader import load_agent_prompt
from simple_agent.tool_middleware import (
    demo_reset,
    direct_reply,
    filter_enabled_tools,
    payment_confirmation,
)
from simple_agent.tools.okf_tools import OKF_TOOLS
from simple_agent.tools.collection_tools import COLLECTION_TOOLS
from simple_agent.tools.payment_tools import PAYMENT_TOOLS
from simple_agent.llm import create_llm
from simple_agent.llm_fallback import LLMFallbackMiddleware
from simple_agent.runtime_settings import AgentProfile
from simple_agent.services.session_store import portfolio_context
from simple_agent.negotiation_continuation import NegotiationContinuationMiddleware


@dynamic_prompt
def runtime_prompt(request: ModelRequest) -> str:
    context = request.runtime.context
    configured = context if isinstance(context, dict) else {}
    system_prompt = configured.get("system_prompt")
    agent_instructions = configured.get("agent_instructions")
    active_workflow = configured.get("active_workflow")
    scope = portfolio_context(request.runtime)
    commercial_precedence = (
        "\n\nNa UseDigi, os exemplos de negociação do Workflow orientam apenas a "
        "redação. Use a política canônica da sessão e os resultados das ferramentas "
        "como fonte das condições comerciais. Ao responder sobre parcelamento, "
        "informe apenas o limite efetivamente confirmado para a dívida. Se o limite "
        "não estiver confirmado, informe a indisponibilidade da consulta."
        if scope and scope[0] == 2
        else ""
    )

    return (
        load_agent_prompt(
            system_prompt=system_prompt if isinstance(system_prompt, str) else None,
            agent_instructions=agent_instructions
            if isinstance(agent_instructions, str)
            else None,
            workflow=active_workflow if isinstance(active_workflow, str) else None,
        )
        + AgentProfile.model_validate(
            configured.get("agent_profile", {})
        ).instructions()
        + commercial_precedence
    )


ALL_TOOLS = [utc_now, calculator, *OKF_TOOLS, *COLLECTION_TOOLS, *PAYMENT_TOOLS]

graph = create_agent(
    model=create_llm(),
    tools=ALL_TOOLS,
    middleware=[
        demo_reset,
        runtime_prompt,
        NegotiationContinuationMiddleware(),
        filter_enabled_tools,
        LLMFallbackMiddleware(),
        payment_confirmation,
        direct_reply,
    ],
    name="simple_agent",
)
