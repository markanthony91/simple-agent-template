"""Measure the actual owner-to-worker wake path with a loopback provider and fresh DB."""

import argparse
import asyncio
from contextlib import ExitStack
import json
import os
from pathlib import Path
import secrets
import socket
import sys
import time
from unittest.mock import patch

import httpx
import psycopg
import uvicorn

from scripts.benchmark_oss_capacity import (
    Model,
    free_port,
    local_lab,
    observe_claims,
    provision,
    stage,
    start,
    wait_ready,
)
from simple_agent.burst_capacity import app as supervisor


def serve_owner(port):
    # Only this disposable interpreter resolves the fake Railway private hostname.
    resolve = socket.getaddrinfo

    def local_dns(host, *args, **kwargs):
        if host in ("burst-lab.railway.internal", b"burst-lab.railway.internal"):
            host = "127.0.0.1"
        return resolve(host, *args, **kwargs)

    with patch("socket.getaddrinfo", local_dns):
        uvicorn.run(
            "simple_agent.oss_runtime:app",
            host="127.0.0.1",
            port=port,
            access_log=False,
        )


async def traced_supervisor(scope, receive, send):
    async def forward(event):
        if (
            event["type"] == "http.response.start"
            and event["status"] == 200
            and scope.get("path") == "/capacity/wake"
        ):
            with (Path(os.environ["HOME"]) / "wakes").open("a") as stream:
                print(time.monotonic(), file=stream)
        await send(event)

    await supervisor(scope, receive, forward)


async def measure(owner, token, dsn, args, provider, lab):
    phases = []
    first_crossing = None
    phase = "standby"
    async with httpx.AsyncClient(
        headers={"X-Api-Key": token}, trust_env=False, timeout=90
    ) as client:
        assistants = [await provision(client, owner, i) for i in range(2)]
        with psycopg.connect(dsn, autocommit=True) as db, observe_claims(dsn) as marks:

            async def observe():
                nonlocal first_crossing, phase
                while True:
                    if first_crossing is None:
                        row = db.execute(
                            """SELECT extract(epoch FROM clock_timestamp()-min(created_at))
                               FROM langgraph.oss_runs WHERE status='queued'
                               AND queue_channel IN ('web','whatsapp')"""
                        ).fetchone()
                        age = row[0]
                        if age is not None and age >= 0.35:
                            first_crossing = time.monotonic()
                    state = (await client.get(args.burst_url + "/info")).json()["phase"]
                    if state != phase:
                        phases.append((state, time.monotonic()))
                        phase = state
                    await asyncio.sleep(0.05)

            monitor = asyncio.create_task(observe())
            seen = set()
            reports = []
            try:
                for size in args.users:
                    item = await stage(
                        client, [owner], assistants, db, size, args, provider, marks
                    )
                    run_ids = [
                        (str(run), executor)
                        for run, executor in db.execute(
                            "SELECT run_id,executor_service FROM langgraph.oss_runs"
                        )
                        if str(run) not in seen
                    ]
                    seen.update(run for run, _ in run_ids)
                    errors = item["errors"]
                    if (
                        errors
                        or item["db_statuses"] != {"succeeded": size}
                        or item["monotonic_queue_count"] != size
                    ):
                        raise RuntimeError(
                            f"Incomplete or incorrect replies: {errors}, {item['db_statuses']}"
                        )
                    first_enqueue = min(marks[run]["queued"] for run, _ in run_ids)
                    by_executor = {}
                    for run, executor in run_ids:
                        by_executor.setdefault(executor, []).append(
                            marks[run]["running"]
                        )
                    report = {
                        "requests": size,
                        "requests_per_s": round(size / args.spread, 3)
                        if args.spread
                        else None,
                        "executed_by": {k: len(v) for k, v in by_executor.items()},
                        "first_claim_after_stage_first_enqueue_s": {
                            k: round(min(v) - first_enqueue, 3)
                            for k, v in by_executor.items()
                        },
                        "last_request_body_after_stage_start_s": item[
                            "stage_to_last_body_seconds"
                        ],
                        **{
                            k: item[k]
                            for k in (
                                "channels",
                                "peak_running_sampled",
                                "peak_queued_sampled",
                                "queue_seconds",
                                "db_statuses",
                            )
                        },
                    }
                    reports.append(report)
                    print(json.dumps(report), flush=True)
                burst_claims = [
                    marks[str(row[0])]["running"]
                    for row in db.execute(
                        "SELECT run_id FROM langgraph.oss_runs WHERE executor_service='burst'"
                    )
                ]
                wake_file = lab / "wakes"
                wakes = (
                    [float(s) for s in wake_file.read_text().splitlines()]
                    if wake_file.exists()
                    else []
                )
                if burst_claims and not wakes:
                    raise RuntimeError("Worker claimed a run without a successful wake")
                anchor = wakes[0] if wakes else None
                return {
                    "workers_per_service": 4,
                    "requests_spread_seconds": args.spread,
                    "model_seconds": args.model_seconds,
                    "queue_crossing_to_first_wake_s": round(anchor - first_crossing, 3)
                    if anchor and first_crossing
                    else None,
                    "first_wake_to_first_extra_claim_s": round(
                        min(burst_claims) - anchor, 3
                    )
                    if burst_claims
                    else None,
                    "supervisor_phases_seconds_after_first_wake": {
                        p: round(t - anchor, 3) for p, t in phases if anchor
                    },
                    "phases_sample_period_s": 0.05,
                    "accepted_wakes": len(wakes),
                    "stages": reports,
                }
            finally:
                monitor.cancel()
                await asyncio.gather(monitor, return_exceptions=True)


def start_on_demand(stack, env):
    # Production burst supervisor reserves this fixed loopback port for its own child.
    with socket.socket() as probe:
        probe.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        probe.bind(("127.0.0.1", 20992))
    lab = Path(env["HOME"])
    owner_port, burst_port = free_port(), free_port()
    owner = f"http://127.0.0.1:{owner_port}"
    burst_url = f"http://127.0.0.1:{burst_port}"
    env.update(
        RUNTIME_BURST_TOKEN=secrets.token_hex(32),
        RUNTIME_REPLICA_STORAGE_TOKEN=secrets.token_hex(32),
    )
    with patch.dict(os.environ, env, clear=True):
        from simple_agent.services.tool_registry import ToolRegistry

        ToolRegistry()
    worker_env = {
        **env,
        "OSS_RUNTIME_WORKER_ONLY": "true",
        "RAILWAY_SERVICE_ID": "burst",
        "RUNTIME_REPLICA_STORAGE_URL": owner,
    }
    for key in [
        "OKF_DATA_ROOT",
        "SIMULATOR_ROOT",
        "TOOL_REGISTRY_ROOT",
        "SESSION_ROOT",
    ]:
        worker_env[key] = str(lab / "burst" / key)
    extra = start(
        stack,
        [
            sys.executable,
            "-m",
            "uvicorn",
            "scripts.benchmark_burst_ramp:traced_supervisor",
            "--port",
            str(burst_port),
            "--no-access-log",
        ],
        worker_env,
        lab / "burst.log",
    )
    wait_ready(
        lambda: httpx.get(burst_url + "/info").json()["phase"] == "standby",
        extra,
    )
    primary = start(
        stack,
        [
            sys.executable,
            "-c",
            "from scripts.benchmark_burst_ramp import serve_owner; import sys; serve_owner(int(sys.argv[1]))",
            str(owner_port),
        ],
        {
            **env,
            "RUNTIME_BURST_URL": f"http://burst-lab.railway.internal:{burst_port}",
            "RAILWAY_SERVICE_ID": "owner",
        },
        lab / "owner.log",
    )
    wait_ready(lambda: httpx.get(owner + "/info").is_success, primary)
    return owner, burst_url


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--users", type=int, nargs="+", default=[40, 80, 120, 160, 200])
    parser.add_argument("--spread", type=float, default=20)
    parser.add_argument("--model-seconds", type=float, default=1)
    args = parser.parse_args()
    if (
        args.output.exists()
        or not all(2 <= n <= 1000 for n in args.users)
        or not 0 <= args.spread <= 600
        or not 0 < args.model_seconds <= 5
    ):
        parser.error("invalid dimensions or existing output")
    args.workers, args.replicas, args.fair_queue, args.replica_loss = 4, 2, True, False
    args.turns, args.think, args.arrivals, args.whatsapp_percent = 1, 0, None, 50
    with local_lab(args, Model) as (_, provider, token, dsn, env), ExitStack() as stack:
        lab = Path(env["HOME"])
        with patch.dict(os.environ, env, clear=True):
            from simple_agent.services.okf_store import PersistentOKFStore
            from simple_agent.services.simulator_store import SimulatorStore

            SimulatorStore()
            PersistentOKFStore().import_bundle(
                "rampa", "0.2", {"index.md": "# Teste sintetico"}
            )
        owner, args.burst_url = start_on_demand(stack, env)
        report = asyncio.run(measure(owner, token, dsn, args, provider, lab))
        args.output.write_text(json.dumps(report, indent=2) + "\n")


if __name__ == "__main__":
    main()
