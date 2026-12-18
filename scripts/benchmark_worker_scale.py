"""Compare 4/8/12 local slots and drain back to 4 with a single HTTP origin."""

import argparse
import asyncio
from collections import Counter, defaultdict
import json
import os
from pathlib import Path
import secrets
from unittest.mock import patch

import httpx
import psycopg

from scripts.benchmark_oss_capacity import (
    Model,
    local_lab,
    observe_claims,
    provision,
    stage,
)

SCOPES = (2, 5)


class OrderedModel(Model):
    @staticmethod
    def valid_history(user, tag):
        # Require the immediately preceding turn, even when it ran on another service.
        prefix, n = tag.split("-")
        first = int(n) - len(user) + 1
        return (
            first >= 1
            and len(user) >= min(int(n), 2)
            and all(
                message == f"{prefix}-{index}"
                for index, message in enumerate(user, first)
            )
        )


def worker_env(root, origin, number):
    name = f"worker-{number}"
    return {
        "OSS_RUNTIME_WORKER_ONLY": "true",
        "RUNTIME_REPLICA_STORAGE_URL": origin,
        "RAILWAY_SERVICE_ID": name,
        **{
            k: str(root / name / k)
            for k in (
                "OKF_DATA_ROOT",
                "SESSION_ROOT",
                "SIMULATOR_ROOT",
                "TOOL_REGISTRY_ROOT",
            )
        },
    }


def distribution(rows):
    services = defaultdict(set)
    counts = Counter()
    for thread, service in rows:
        services[thread].add(service)
        counts[service] += 1
    return {
        "executor_turns": dict(counts),
        "threads_on_multiple_services": sum(len(s) > 1 for s in services.values()),
    }


async def measure(args, replica, provider, token, dsn, env):
    root = Path(env["HOME"])
    env.update(
        RUNTIME_REPLICA_STORAGE_TOKEN=secrets.token_hex(32), RAILWAY_SERVICE_ID="owner"
    )
    with patch.dict(os.environ, env, clear=True):
        from simple_agent.services.tool_registry import ToolRegistry
        from simple_agent.services.simulator_store import SimulatorStore
        from simple_agent.services.okf_store import PersistentOKFStore

        ToolRegistry()
        SimulatorStore()
        PersistentOKFStore().import_bundle("scale", "0.2", {"index.md": "# Synthetic"})
    origin, _ = replica("owner")
    workers = []
    reports = []
    async with httpx.AsyncClient(
        headers={"X-Api-Key": token},
        timeout=360,
        trust_env=False,
        limits=httpx.Limits(max_connections=1100),
    ) as client:
        ids = [await provision(client, origin, i, SCOPES) for i in range(2)]
        with psycopg.connect(dsn, autocommit=True) as db, observe_claims(dsn) as marks:
            for count in (0, 1, 2, 0):
                if count:
                    with patch.dict(env, worker_env(root, origin, count)):
                        workers.append(replica(f"worker-{count}"))
                else:
                    while workers:
                        _, process = workers.pop()
                        process.terminate()
                        process.wait(timeout=20)
                for url, _ in workers:
                    info = (await client.get(url + "/info")).json()
                    if info.get("role") != "worker" or not info.get("shared_storage"):
                        raise RuntimeError("invalid private worker")
                before = db.execute(
                    "SELECT coalesce(max(admission_seq),0) FROM langgraph.oss_runs"
                ).fetchone()[0]
                report = await stage(
                    client, [origin], ids, db, args.users, args, provider, marks, SCOPES
                )
                rows = db.execute(
                    "SELECT thread_id,executor_service FROM langgraph.oss_runs WHERE admission_seq>%s",
                    (before,),
                ).fetchall()
                report.update(distribution(rows), slots=(count + 1) * args.workers)
                reports.append(report)
                print(
                    report["slots"],
                    report["executor_turns"],
                    report["errors"],
                    report["end_seconds"],
                    flush=True,
                )
                args.output.write_text(
                    json.dumps(
                        {
                            "users": args.users,
                            "arrivals": args.arrivals,
                            "spread_s": args.spread,
                            "model_s": args.model_seconds,
                            "stages": reports,
                        },
                        indent=2,
                    )
                    + "\n"
                )
                expected = {"owner"} | {f"worker-{i + 1}" for i in range(count)}
                if set(report["executor_turns"]) != expected:
                    raise RuntimeError("not all expected services handled turns")
                if (
                    report["errors"]
                    or report["db_statuses"] != {"succeeded": args.arrivals}
                    or report["monotonic_queue_count"] != args.arrivals
                    or len(rows) != args.arrivals
                    or report["accepted_run_headers"] != args.arrivals
                    or report["model_calls"] != args.arrivals
                ):
                    raise RuntimeError("failed load stage")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--users", type=int, default=30)
    parser.add_argument("--arrivals", type=int, default=60)
    parser.add_argument("--spread", type=float, default=10)
    parser.add_argument("--model-seconds", type=float, default=1)
    args = parser.parse_args()
    if (
        args.output.exists()
        or not 2 <= args.users <= 1000
        or not args.users <= args.arrivals <= 20000
        or not 0 < args.spread <= 3600
        or not 0 < args.model_seconds <= 10
    ):
        parser.error("invalid dimensions or output already exists")
    args.workers, args.replicas, args.fair_queue, args.replica_loss = 4, 3, True, False
    args.whatsapp_percent = 0
    with local_lab(args, OrderedModel) as lab:
        asyncio.run(measure(args, *lab))


if __name__ == "__main__":
    main()
