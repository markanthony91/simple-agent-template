"""User-visible steps for a synthetic payment quote and its later acceptance."""

import json
from uuid import uuid4

from langchain_core.messages import AIMessage, HumanMessage

from simple_agent.tool_middleware import render_direct_reply
from simple_agent.tools.payment_tools import generate_payment_offer


def reply_to_quote(rt, preview, reply="Confirmo o acordo"):
    assert preview["created"] is False and preview["simulated"] is True
    summary = render_direct_reply("generate_payment_offer", preview)
    assert summary
    rt.state["messages"].extend(
        [
            AIMessage(
                content=summary,
                additional_kwargs={"payment_quote_id": preview["offer"]["offer_id"]},
            ),
            HumanMessage(content=reply, id=str(uuid4())),
        ]
    )


def accept_payment(rt, **terms):
    preview = json.loads(generate_payment_offer.func(runtime=rt, **terms))
    reply_to_quote(rt, preview)
    return json.loads(generate_payment_offer.func(runtime=rt, **terms))
