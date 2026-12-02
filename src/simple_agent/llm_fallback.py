"""Retry only a failed model inference, before any response chunk is emitted."""

import json
import logging
import socket

import httpx
from langchain.agents.middleware import AgentMiddleware
from langchain_core.callbacks import BaseCallbackHandler
from openai import APIConnectionError, APIStatusError

from simple_agent.llm import create_llm
from simple_agent.runtime_settings import LLMIntegration

logger = logging.getLogger("simple_agent.llm")


class StreamStarted(BaseCallbackHandler):
    run_inline = True

    def __init__(self):
        self.started = False

    def on_llm_new_token(self, token, **kwargs):
        # Even an empty/tool chunk may already have reached a stream consumer.
        self.started = True


def retryable(error, guard):
    return not guard.started and (
        isinstance(error, (APIConnectionError, httpx.TransportError))
        or isinstance(error, APIStatusError)
        and (error.status_code in {408, 429} or error.status_code >= 500)
    )


def model_routes(request):
    return routes_for_context(request.runtime.context)


def routes_for_context(context):
    configured = context if isinstance(context, dict) else {}
    if "_runtime_llm_routes" in configured:
        routes = configured["_runtime_llm_routes"]
        return routes["primary"], routes["fallback"]
    settings = LLMIntegration.model_validate(configured.get("llm_integration", {}))

    def route(connection):
        if not connection:
            return None
        return {
            "connection": connection,
            "model": create_llm() if connection == "default" else create_llm(connection),
        }

    return route(settings.primary), route(settings.fallback)


def routed_request(request, route, guard, fallback=False):
    model = route["model"]
    request_tags = getattr(getattr(request, "model", None), "tags", None) or []
    return request.override(
        model=model.model_copy(
            update={
                "callbacks": [guard],
                "tags": list(dict.fromkeys([*(model.tags or []), *request_tags])),
                "metadata": {"llm_connection": route["connection"], "fallback_used": fallback},
            }
        )
    )


def annotate(response, route, fallback):
    for message in response.result:
        message.additional_kwargs["llm_route"] = {
            "connection": route["connection"],
            "model": route["model"].model_name,
            "fallback_used": fallback,
        }
    return response


def log_fallback(primary, fallback, error):
    logger.warning(
        json.dumps(
            {
                "event": "LLM_FALLBACK",
                "hostname": socket.gethostname(),
                "primary": primary["connection"],
                "fallback": fallback["connection"],
                "error_type": type(error).__name__,
                "status_code": getattr(error, "status_code", None),
            }
        )
    )


class LLMFallbackMiddleware(AgentMiddleware):
    def wrap_model_call(self, request, handler):
        primary, fallback = model_routes(request)
        guard = StreamStarted()
        try:
            response = handler(routed_request(request, primary, guard))
        except Exception as error:
            if not fallback or not retryable(error, guard):
                raise
            log_fallback(primary, fallback, error)
            response = handler(
                routed_request(request, fallback, StreamStarted(), True)
            )
            return annotate(response, fallback, True)
        return annotate(response, primary, False)

    async def awrap_model_call(self, request, handler):
        primary, fallback = model_routes(request)
        guard = StreamStarted()
        try:
            response = await handler(routed_request(request, primary, guard))
        except Exception as error:
            if not fallback or not retryable(error, guard):
                raise
            log_fallback(primary, fallback, error)
            response = await handler(
                routed_request(request, fallback, StreamStarted(), True)
            )
            return annotate(response, fallback, True)
        return annotate(response, primary, False)
