"""Time SQL completion detection with an optional Redis notification, on local test stores."""

import asyncio
import json
import os
from statistics import median
from time import monotonic
from urllib.parse import urlsplit
from uuid import uuid4

import psycopg
from psycopg.conninfo import conninfo_to_dict
import redis
import redis.asyncio as async_redis

from simple_agent import oss_runtime as runtime


async def main():
    db_url = os.environ["OSS_REDIS_TEST_DATABASE_URL"]
    redis_url = os.environ["OSS_REDIS_TEST_URL"]
    pg_host = conninfo_to_dict(db_url).get("host", "")
    if not (pg_host in {"localhost", "127.0.0.1"} or pg_host.startswith("/tmp/")):
        raise ValueError("local_test_postgres_required")
    if urlsplit(redis_url).hostname not in {"127.0.0.1", "localhost"}:
        raise ValueError("local_test_redis_required")
    durations = (15, 45, 95, 135, 185, 225, 450, 900)
    results = {}
    async with async_redis.Redis.from_url(
        redis_url, decode_responses=True, max_connections=2
    ) as events:
        with (
            psycopg.connect(db_url, autocommit=True) as db,
            redis.Redis.from_url(redis_url) as publisher,
        ):
            db.execute(
                "CREATE TEMP TABLE wait_sample (id uuid primary key, done boolean not null)"
            )
            for mode, client in (("poll", None), ("events", events)):
                reads = 0
                peak_clients = 0
                latencies = []

                def fetch(key):
                    nonlocal reads
                    reads += 1
                    done = db.execute(
                        "SELECT done FROM wait_sample WHERE id=%s", (key,)
                    ).fetchone()[0]
                    return {"status": "succeeded" if done else "running"}

                # Only this isolated benchmark process substitutes the SQL reader.
                runtime._run_row = fetch
                for duration in durations:
                    key = str(uuid4())
                    db.execute("INSERT INTO wait_sample VALUES (%s, false)", (key,))

                    async def worker():
                        nonlocal peak_clients
                        await asyncio.sleep(duration / 1000)
                        peak_clients = max(
                            peak_clients, publisher.info("clients")["connected_clients"]
                        )
                        runtime._publish(publisher, key, "messages", "example")
                        db.execute(
                            "UPDATE wait_sample SET done=true WHERE id=%s", (key,)
                        )
                        committed = monotonic()
                        runtime._publish(publisher, key, "succeeded")
                        return committed

                    completed = asyncio.create_task(worker())
                    row = await runtime._wait_for_terminal_run(
                        key, monotonic() + 3, client
                    )
                    observed = monotonic()
                    assert row == {"status": "succeeded"}
                    latencies.append(round(1000 * (observed - await completed), 1))
                results[mode] = {
                    "samples": len(latencies),
                    "commit_to_result_ms": latencies,
                    "median_ms": median(latencies),
                    "max_ms": max(latencies),
                    "pg_result_reads": reads,
                    "redis_clients_peak": peak_clients,
                }
    print(json.dumps(results, indent=2))


if __name__ == "__main__":
    asyncio.run(main())
