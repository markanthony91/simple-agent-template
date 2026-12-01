"""Run the existing capacity probe against the disposable Phase 06 Railway project."""

import argparse
import asyncio
from collections import Counter
from contextlib import contextmanager
from http.server import ThreadingHTTPServer
import json
import os
import socket
import sys
import threading
import time
from urllib.parse import urlparse

import httpx
import psycopg
from uvicorn import Config

from scripts.apply_postgres_migrations import main as migrate
from scripts.benchmark_oss_capacity import Model, observe_claims, provision, stage
from simple_agent.serve_oss import RuntimeServer, app
from simple_agent.services.tool_registry import ToolRegistry

LAB_PROJECT = "918b9c21-4d05-4b5f-8b3f-d9e959c2a7a3"
API = "http://[::1]:2024"
PRIVATE_API = "http://runtime-api.railway.internal:2024"


def lab_dsn():
    dsn = os.environ["SESSION_DATABASE_URL"]
    if (
        os.getenv("RAILWAY_PROJECT_ID") != LAB_PROJECT
        or urlparse(dsn).hostname != "lab-db.railway.internal"
        or urlparse(os.environ["OSS_RUNTIME_REDIS_URL"]).hostname
        != "lab-cache.railway.internal"
        or os.environ["LLM_BASE_URL"] != "http://runtime-api.railway.internal:20501/v1"
    ):
        raise SystemExit(
            "Apenas o projeto e dependências privados da Fase 06 são aceitos."
        )
    return dsn


def serve(role, dsn):
    for _ in range(60):
        try:
            if role == "api":
                with psycopg.connect(dsn, connect_timeout=2):
                    break
            elif httpx.get(
                PRIVATE_API + "/info", timeout=2, trust_env=False
            ).is_success:
                break
        except (psycopg.OperationalError, httpx.RequestError):
            pass
        time.sleep(2)
    else:
        raise SystemExit("Dependência do laboratório indisponível.")
    if role == "api":
        migrate()
        ToolRegistry()
    else:
        # The standard executor tag identifies a service. Use the hostname in the lab.
        os.environ["RAILWAY_SERVICE_ID"] = socket.gethostname()
    # Uvicorn's IPv6 wildcard can leave the IPv4 deployment probe unreachable.
    with socket.socket(socket.AF_INET6, socket.SOCK_STREAM) as listener:
        listener.setsockopt(socket.IPPROTO_IPV6, socket.IPV6_V6ONLY, 0)
        listener.bind(("::", 2024))
        RuntimeServer(Config(app, access_log=False)).run(sockets=[listener])


class PrivateModelServer(ThreadingHTTPServer):
    address_family = socket.AF_INET6


@contextmanager
def provider_for(delay):
    with PrivateModelServer(("::", 20501), Model) as provider:
        provider.delay = delay
        provider.calls = Counter()
        provider.gates = {}
        thread = threading.Thread(target=provider.serve_forever, daemon=True)
        thread.start()
        try:
            yield provider
        finally:
            provider.shutdown()
            thread.join()


def remove_probe(db):
    db.execute("""
        DROP TRIGGER IF EXISTS lab_enqueue ON langgraph.oss_runs;
        DROP TRIGGER IF EXISTS lab_claim ON langgraph.oss_runs;
        DROP FUNCTION IF EXISTS lab_notify_run();
        """)


async def benchmark(args, dsn):
    async with httpx.AsyncClient(
        trust_env=False,
        timeout=180,
        headers={"X-Api-Key": os.environ["OSS_RUNTIME_API_TOKEN"]},
    ) as client:
        assistants = [await provision(client, API, i) for i in range(2)]
        args.arrivals = None
        args.turns = 1
        args.spread = 0
        args.think = 0
        args.whatsapp_percent = 50
        args.fair_queue = True
        with (
            psycopg.connect(dsn, autocommit=True) as db,
            provider_for(args.delay) as model,
        ):
            remove_probe(db)
            try:
                with observe_claims(dsn) as marks:
                    result = await stage(
                        client, [API], assistants, db, args.users, args, model, marks
                    )
            finally:
                remove_probe(db)
            result["by_executor"] = dict(
                db.execute(
                    "SELECT executor_service,count(*) FROM langgraph.oss_runs "
                    "WHERE assistant_id=ANY(%s::text[]) AND status='succeeded' GROUP BY executor_service",
                    (assistants,),
                ).fetchall()
            )
            result["pg_max_connections"] = int(
                db.execute("SHOW max_connections").fetchone()[0]
            )
            result["runs_per_second"] = round(args.users / result["seconds"], 3)
            print(json.dumps(result), flush=True)
            return (
                not result["errors"]
                and result["db_statuses"] == {"succeeded": args.users}
                and result["model_calls"] == result["unique_db_runs"] == args.users
                and len(result["by_executor"]) >= args.expect_executors
            )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("role", choices=("api", "worker", "bench"))
    parser.add_argument(
        "--users", type=int, default=48, choices=range(2, 101), metavar="2..100"
    )
    parser.add_argument("--delay", type=float, default=0.5)
    parser.add_argument("--expect-executors", type=int, choices=(1, 2), default=1)
    args = parser.parse_args()
    dsn = lab_dsn()
    if args.role != "bench":
        serve(args.role, dsn)
    if not 0 < args.delay <= 10:
        parser.error("delay must be within (0, 10]")
    return 0 if asyncio.run(benchmark(args, dsn)) else 1


if __name__ == "__main__":
    sys.exit(main())
