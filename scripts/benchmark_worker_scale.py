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


async def interrupt_busy_worker(db, provider, process, arrivals):
    # Stop only the subprocess returned by the disposable lab, never a user PID.
    async with asyncio.timeout(30):
        while True:
            if len(provider.calls) == 12:
                running, queued, victim = db.execute("""
                    SELECT count(*) FILTER (WHERE status='running'),
                           count(*) FILTER (WHERE status='queued'),
                           count(*) FILTER (WHERE status='running' AND executor_service='worker-2')
                    FROM langgraph.oss_runs
                """).fetchone()
                if (running, queued, victim) == (12, arrivals - 12, 4):
                    process.kill()
                    process.wait(timeout=5)
                    return {"running": running, "queued": queued, "interrupted": victim}
            await asyncio.sleep(0.02)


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
            stages = (args.slots // args.workers - 1,) if args.slots else (0, 1, 2, 0)
            for count in stages:
                for number in range(len(workers) + 1, count + 1):
                    with patch.dict(env, worker_env(root, origin, number)):
                        workers.append(replica(f"worker-{number}"))
                if not count:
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
                async with asyncio.TaskGroup() as group:
                    if args.drop_worker:
                        loss = group.create_task(
                            interrupt_busy_worker(
                                db, provider, workers[-1][1], args.arrivals
                            )
                        )
                    report = await stage(
                        client,
                        [origin],
                        ids,
                        db,
                        args.users,
                        args,
                        provider,
                        marks,
                        SCOPES,
                    )
                if args.drop_worker:
                    report["loss"] = loss.result()
                    report["loss"]["worker_lost"] = db.execute(
                        "SELECT count(*) FROM langgraph.oss_runs "
                        "WHERE executor_service='worker-2' AND error_code='worker_lost' AND status='failed'"
                    ).fetchone()[0]
                    report["loss"]["repeated_calls"] = sum(
                        n - 1 for n in provider.calls.values()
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
                errors = {}
                statuses = {"succeeded": args.arrivals}
                if args.drop_worker:
                    # A lost turn may have produced an external effect. Never replay blindly.
                    if (
                        report["loss"]["worker_lost"] != 4
                        or report["loss"]["repeated_calls"]
                    ):
                        raise RuntimeError("unexpected worker loss outcome")
                    errors = {"run_failed": 4}
                    statuses = {"succeeded": args.arrivals - 4, "failed": 4}
                if (
                    report["errors"] != errors
                    or report["db_statuses"] != statuses
                    or report["monotonic_queue_count"] != args.arrivals
                    or len(rows) != args.arrivals
                    or report["accepted_run_headers"] != args.arrivals
                    or report["model_calls"] != args.arrivals
                ):
                    raise RuntimeError("failed load stage")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument(
        "--slots", type=int, choices=(4, 8, 12), help="measure only this configuration"
    )
    parser.add_argument(
        "--drop-worker",
        action="store_true",
        help="interrupt four in-flight turns on the last local worker (requires 12 slots and one burst)",
    )
    parser.add_argument("--users", type=int, default=30)
    parser.add_argument("--arrivals", type=int, default=60)
    parser.add_argument("--spread", type=float, default=10)
    parser.add_argument("--model-seconds", type=float, default=1)
    args = parser.parse_args()
    if args.drop_worker and not (
        args.slots == 12
        and 12 < args.arrivals == args.users
        and 0 < args.spread < args.model_seconds
    ):
        parser.error(
            "use --slots 12, users=arrivals > 12 and spread shorter than model time"
        )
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
