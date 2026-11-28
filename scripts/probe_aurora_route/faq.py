"""Compare the published Runtime's scoped FAQ graph in isolated processes."""

import argparse
import inspect
import json

from railway_probe import TARGETS, railway_json


def probe(mode):
    import copy
    import json
    import logging
    import os
    import re
    from time import perf_counter
    from uuid import uuid4

    from langgraph.checkpoint.memory import InMemorySaver
    from simple_agent import oss_runtime as rt

    logging.disable(logging.CRITICAL)
    assistant_id = "a16e3888-891f-4c5e-8cdc-7d5d08321aca"
    with rt._db() as db:
        db.execute("SET TRANSACTION READ ONLY")
        assistant = rt._assistant(db, assistant_id)
    context = dict(assistant["context"])
    assert (
        assistant["graph_id"] == "agent"
        and str(context["portfolio_context"]["scope_id"]) == "7"
    )
    if mode == "baseline":
        os.environ.pop("OKF_PUBLIC_FAQ_SCOPES", None)
    allowed = {"okf_index", "okf_list", "okf_search", "okf_read", "okf_read_section"}
    context["allowed_tools"] = sorted(set(context["allowed_tools"]) & allowed)
    graph = copy.copy(rt.GRAPHS["agent"])
    graph.checkpointer = InMemorySaver()
    routes = rt.resolve_routes(context, assistant_id)
    context["_runtime_llm_routes"] = routes
    paths = set()
    calls = []

    def inspect_request(request):
        payload = json.loads(request.content)
        assert len(calls) < 6 and all(
            t["function"]["name"] in allowed for t in payload.get("tools", [])
        )
        calls.append(payload["model"])
        for message in payload["messages"]:
            if message.get("role") == "tool" and str(
                message.get("tool_call_id", "")
            ).startswith("faq_"):
                result = json.loads(message["content"])
                paths.add(result["path"])

    for route in (v for v in routes.values() if v):
        route["model"].http_client.event_hooks["request"].append(inspect_request)

    cases = [
        (
            "vigente",
            "Qual é o prazo vigente da Consulta Lume na Aurora Sintética? Quero apenas o prazo atual.",
            r"45\s+dias",
            "knowledge/consulta-lume.md",
        ),
        (
            "atendimento",
            "Qual é o horário de funcionamento do chat do aplicativo da Aurora Sintética? Quero saber apenas sobre o chat.",
            r"24\s*(?:h|horas)",
            "atendimento.md",
        ),
        (
            "histórico",
            "Na Consulta Lume o prazo mudou? Qual era o prazo anterior e qual está em vigor hoje?",
            r"(?:30|45)\s+dias",
            "knowledge/consulta-lume.md",
        ),
    ]
    report = []
    for label, question, pattern, source in cases:
        paths.clear()
        calls.clear()
        answer = ""
        useful = None
        start = perf_counter()
        for _, value in graph.stream(
            {"messages": [{"type": "human", "content": question}]},
            {
                **(assistant.get("config") or {}),
                "configurable": {"thread_id": str(uuid4())},
            },
            context=context,
            stream_mode=["messages"],
        ):
            event = rt._assistant_text_event(value)
            if event:
                answer += event[0]["content"]
                if useful is None and re.search(pattern, answer, re.I):
                    useful = round((perf_counter() - start) * 1000)
        report.append(
            {
                "case": label,
                "first_fact_ms": useful,
                "total_ms": round((perf_counter() - start) * 1000),
                "read_expected_page_before_model": "INSTITUTIONS/aurora-sintetica/"
                + source
                in paths,
                "outside_institution": any(
                    not p.startswith("INSTITUTIONS/aurora-sintetica/") for p in paths
                ),
                "both_durations": all(
                    re.search(rf"{n}\s+dias", answer, re.I) for n in (30, 45)
                ),
                "provider_calls": len(calls),
                "models": sorted(set(calls)),
            }
        )
    print(
        "SAFE "
        + json.dumps(
            {"scope": 7, "version": assistant["version"], "mode": mode, "cases": report}
        )
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mode", choices=["baseline", "deployed"])
    mode = parser.parse_args().mode
    source = inspect.getsource(probe) + f"\nprobe({mode!r})"
    print(json.dumps(railway_json(*TARGETS["route"][:2], source), indent=2))
