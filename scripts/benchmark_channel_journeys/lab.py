"""Exercise the actual HTTP Runtime, gateway and Playground using local-only fixtures."""

import argparse
import json
import os
from pathlib import Path
from contextlib import ExitStack
import subprocess
import sys
import time
from http.server import BaseHTTPRequestHandler
from unittest.mock import patch
from uuid import uuid4
from psycopg.types.json import Jsonb

import httpx
import psycopg

from scripts.benchmark_oss_capacity import local_lab

TOOL_NAMES = ["okf_read", "verify_and_get_customer", "generate_payment_offer"]
CASES = [("Alfa", "segunda"), ("Beta", "sexta")]


def folder(institution):
    return f"COMPANIES/lab/INSTITUTIONS/{institution.lower()}/cartao_de_credito"


class JourneyModel(BaseHTTPRequestHandler):
    def log_message(self, *_):
        pass

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["content-length"])))
        history = body["messages"]
        idx = max(i for i, m in enumerate(history) if m["role"] == "user")
        question = history[idx]["content"]
        if isinstance(question, list):
            question = " ".join(p.get("text", "") for p in question)
        institution, day = next(
            pair for pair in CASES if f"LAB-{pair[0]}" in str(history[0]["content"])
        )
        results = [m["content"] for m in history[idx + 1 :] if m["role"] == "tool"]
        tool = None
        path = folder(institution)
        if "plantão" in question:
            if not results:
                tool = ("okf_read", {"path": path + "/faq.md"})
            answer = (
                "O plantão abre na " + day + "."
                if results and day in results[-1]
                else "Sem fonte."
            )
        elif "CPF" in question:
            if not results:
                tool = (
                    "verify_and_get_customer",
                    {"cpf": "12345678900", "full_name": "João da Silva"},
                )
            answer = (
                "Identidade confirmada."
                if results and json.loads(results[-1]).get("verified")
                else "Identidade pendente."
            )
        elif "PIX" in question:
            if not results:
                tool = ("okf_read", {"path": path + "/politica.md"})
            elif len(results) == 1 and "OKF_CANONICAL_PATH" in results[0]:
                tool = (
                    "generate_payment_offer",
                    {
                        "payment_type": "cash",
                        "method": "pix",
                        "policy_path": path + "/politica.md",
                        "installments": 1,
                    },
                )
            answer = "Sem autorização para concluir."
        else:
            answer = "Olá! Como posso ajudar?"
        name = tool[0] if tool else "text"
        self.server.calls[name] += 1
        cid = uuid4().hex
        if tool:
            delta = {
                "role": "assistant",
                "tool_calls": [
                    {
                        "index": 0,
                        "id": cid,
                        "type": "function",
                        "function": {"name": name, "arguments": json.dumps(tool[1])},
                    }
                ],
            }
        else:
            delta = {"role": "assistant", "content": answer}
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.end_headers()
        time.sleep(self.server.delay)
        for part, stop in [(delta, None), ({}, "tool_calls" if tool else "stop")]:
            record = {
                "id": "chatcmpl-" + cid,
                "object": "chat.completion.chunk",
                "created": 1,
                "model": "local-script",
                "choices": [{"index": 0, "delta": part, "finish_reason": stop}],
            }
            self.wfile.write(("data: " + json.dumps(record) + "\n\n").encode())
            self.wfile.flush()
        self.wfile.write(b"data: [DONE]\n\n")


def seed():
    from simple_agent.services.okf_store import PersistentOKFStore
    from simple_agent.services.simulator_store import SimulatorStore, DEFAULT_FIXTURE

    files = {"index.md": "# Laboratório de jornadas"}
    for i, (inst, day) in enumerate(CASES):
        root = folder(inst)
        SimulatorStore.for_portfolio(71 + i).save(
            {**DEFAULT_FIXTURE, "company": "lab", "institution": inst}
        )
        files[root + "/faq.md"] = (
            f"---\ntype: Knowledge\n---\n# Plantão\nO plantão funciona na {day}."
        )
        files[root + "/politica.md"] = f"""---
type: Policy
status: published
institution: {inst}
product: cartao_de_credito
negotiation:
  max_installments: 1
  max_discount_percentage: "0"
  offer_discount_percentage: "0"
  payment_types: [cash]
payment:
  methods: [pix]
  methods_by_payment_type: {{cash: [pix]}}
  delivery_channels: [email]
---
# Condição sintética
Pagamento à vista por PIX."""
    PersistentOKFStore().import_bundle("jornadas-lab", "0.2", files)


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--users", type=int, default=10)
    ap.add_argument("--spread", type=int, default=30)
    ap.add_argument("--model-seconds", type=float, default=1)
    ap.add_argument("--output", type=Path, required=True)
    ap.add_argument(
        "--on-demand-runtime",
        action="store_true",
        help="Use the production burst supervisor, starting in standby",
    )
    ap.add_argument("--channels", type=Path, required=True)
    ap.add_argument("--gateway", type=Path, required=True)
    ap.add_argument("--playground", type=Path, required=True)
    args = ap.parse_args()
    if (
        (args.output.exists() or Path(str(args.output) + ".partial").exists())
        or not 2 <= args.users <= 1000
        or not 0 <= args.spread <= 3600
        or not 0 <= args.model_seconds <= 5
    ):
        ap.error("invalid dimensions or existing output")
    args.replicas, args.workers, args.replica_loss, args.fair_queue = 2, 4, False, True
    with (
        local_lab(args, JourneyModel) as (replica, provider, token, dsn, env),
        ExitStack() as stack,
    ):
        with patch.dict(os.environ, env, clear=True):
            seed()
        if args.on_demand_runtime:
            from scripts.benchmark_burst_ramp import start_on_demand

            origin, _ = start_on_demand(stack, env)
        else:
            origin = replica("owner")[0]
            replica("extra")
        routes = []
        threads = [str(uuid4()) for _ in range(args.users)]
        with httpx.Client(
            base_url=origin, headers={"X-Api-Key": token}, trust_env=False
        ) as client:
            for i, (institution, _) in enumerate(CASES):
                scope, tenant = 71 + i, str(uuid4())
                body = {
                    "graph_id": "agent",
                    "name": "LAB-" + institution,
                    "metadata": {
                        "zerai_scope_id": str(scope),
                        "zerai_tenant_id": tenant,
                    },
                    "context": {
                        "agent_profile": {"name": "LAB-" + institution},
                        "system_prompt": "LAB-" + institution,
                        "agent_instructions": "Teste de homologação sintético.",
                        "active_workflow": "",
                        "allowed_tools": TOOL_NAMES,
                        "portfolio_context": {
                            "scope_id": str(scope),
                            "tenant_id": tenant,
                        },
                    },
                }
                r = client.post("/assistants", json=body)
                r.raise_for_status()
                routes.append(
                    {
                        "scope_id": scope,
                        "tenant_id": tenant,
                        "assistant_id": r.json()["assistant_id"],
                        "runtime_target": "homologation",
                        "waba_id": "1111100000",
                        "phone_number_id": str(2222200000 + i),
                    }
                )
        with patch.dict(os.environ, env, clear=True):
            from simple_agent.services.session_store import SessionStore

            sessions = SessionStore()
            for i, thread in enumerate(threads):
                r = routes[i % 2]
                sessions.ensure_portfolio(thread, r["scope_id"], r["tenant_id"])
        with psycopg.connect(dsn) as db:
            local = db.info.get_parameters()
            assert local["host"].startswith("/tmp/oss-runtime-lab-")
            admin_id = str(uuid4())
            record = {
                "assistant_id": admin_id,
                "graph_id": "okf_admin",
                "name": "Lab admin",
                "version": 1,
                "context": {},
                "config": {},
            }
            db.execute(
                "INSERT INTO langgraph.legacy_assistants(assistant_id,graph_id,record,source_sha256,hostname) VALUES(%s,%s,%s,%s,%s)",
                (admin_id, "okf_admin", Jsonb(record), "synthetic", "lab"),
            )
        config = {
            "canais": str(args.channels.resolve()),
            "users": args.users,
            "spread": args.spread,
            "gateway": str(args.gateway.resolve()),
            "playground": str(args.playground.resolve()),
            "runtime": origin,
            "onDemandRuntime": args.on_demand_runtime,
            "key": token,
            "routes": routes,
            "threads": threads,
            "socket": local["host"],
            "port": local["port"],
            "redis": env["OSS_RUNTIME_REDIS_URL"],
            "output": str(args.output.resolve()),
        }
        js = Path(__file__).with_name("channels.mjs")
        res = subprocess.run(
            ["node", str(js)],
            input=json.dumps(config),
            text=True,
            env={
                k: v
                for k, v in os.environ.items()
                if k in ("PATH", "HOME", "PLAYWRIGHT_BROWSERS_PATH", "TZ", "LANG")
            },
        )
        if args.output.exists():
            report = json.loads(args.output.read_text())
            report["model_seconds_per_inference"] = args.model_seconds
            report["stagger_seconds"] = args.spread
            report["model_calls"] = dict(provider.calls)
            with psycopg.connect(dsn) as db:
                if args.on_demand_runtime:
                    report["runtime_executor_counts"] = dict(
                        db.execute(
                            "SELECT executor_service,count(*) FROM langgraph.oss_runs GROUP BY executor_service"
                        )
                    )
                report["runtime_states"] = dict(
                    db.execute(
                        "SELECT status,count(*) FROM langgraph.oss_runs GROUP BY status"
                    )
                )
                web = db.execute(
                    """SELECT count(*),
                              count(*) FILTER (WHERE result->'messages'->-1->>'content' ILIKE '%Resumo da sua negociação%')
                       FROM langgraph.oss_runs
                       WHERE queue_channel = 'web' AND status = 'succeeded'
                         AND input::text ILIKE '%confirmo o pagamento%'"""
                ).fetchone()
                report["web_backend_observation"] = {
                    "summary_requests_succeeded": web[0],
                    "results_with_summary": web[1],
                }
                report["simulated_agreements"], report["sessions_with_agreement"] = (
                    db.execute(
                        "SELECT count(*),count(DISTINCT origin_session_id) FROM runtime.payment_agreements"
                    ).fetchone()
                )
            args.output.write_text(json.dumps(report, indent=2) + "\n")
            if (
                report["sessions_with_agreement"] != args.users
                or report["simulated_agreements"] != args.users
                or web[0] != web[1]
                or report["web_pix_visible_after_reload"] != web[0]
                or report["runtime_states"].get("succeeded", 0)
                != sum(report["runtime_states"].values())
            ):
                return 1
        return res.returncode


if __name__ == "__main__":
    sys.exit(main())
