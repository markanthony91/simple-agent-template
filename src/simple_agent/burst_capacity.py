"""Keep one extra executor service warm under pressure or ahead of a campaign."""

import asyncio
import hmac
import logging
import os
import sys
import time
from contextlib import asynccontextmanager, suppress
from urllib.parse import urlsplit

import httpx
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.routing import Route

log = logging.getLogger(__name__)
LEASE_SECONDS = 90


def wake(seconds=LEASE_SECONDS):
    url = os.environ["RUNTIME_BURST_URL"]
    host = urlsplit(url)
    if (
        host.scheme != "http"
        or not (host.hostname or "").endswith(".railway.internal")
        or host.username
        or host.password
        or host.path not in {"", "/"}
        or host.query
        or host.fragment
    ):
        raise ValueError("invalid_burst_service_url")
    token = os.environ["RUNTIME_BURST_TOKEN"]
    if len(token) < 32 or not 10 <= seconds <= 3600:
        raise ValueError("invalid_burst_configuration")
    with httpx.Client(trust_env=False, timeout=4) as client:
        response = client.post(
            url.rstrip("/") + "/capacity/wake",
            headers={"Authorization": "Bearer " + token},
            json={"seconds": seconds},
        )
        response.raise_for_status()
        return response.json()


def watch_queue(stop, connection):
    """Owner samples only counts and age. The first claim stays on the warm replica."""
    next_attempt = held_until = 0.0
    while not stop.wait(1):
        now = time.monotonic()
        if now < next_attempt:
            continue
        try:
            with connection() as db:
                row = db.execute("""SELECT
                    count(*) FILTER (WHERE status='running') AS busy,
                    coalesce(extract(epoch FROM clock_timestamp()-min(created_at)
                        FILTER (WHERE status='queued')),0) AS oldest
                    FROM langgraph.oss_runs WHERE status IN ('queued','running')
                    AND queue_channel IN ('web','whatsapp')""").fetchone()
            if row["oldest"] >= 0.35 or (
                now < held_until
                and row["busy"] >= int(os.getenv("OSS_RUNTIME_WORKERS", "4"))
            ):
                wake()
                if now >= held_until:
                    log.info("Runtime burst requested for queued conversations")
                held_until = now + LEASE_SECONDS
                next_attempt = now + 15
        except Exception as exc:
            # Losing the scaler must leave the primary API and its workers available.
            log.warning("Runtime burst check failed (%s)", type(exc).__name__)
            next_attempt = now + 5


async def _manage(app):
    child = None
    try:
        while True:
            if time.monotonic() < app.state.until:
                if child is None or child.returncode is not None:
                    child = await asyncio.create_subprocess_exec(
                        sys.executable,
                        "-m",
                        "uvicorn",
                        "simple_agent.oss_runtime:app",
                        "--host",
                        "127.0.0.1",
                        "--port",
                        "20992",
                        "--no-access-log",
                    )
                    app.state.phase = "starting"
                    log.info("Starting burst workers")
                if app.state.phase == "starting":
                    try:
                        async with httpx.AsyncClient(
                            trust_env=False, timeout=1
                        ) as client:
                            result = await client.get("http://127.0.0.1:20992/info")
                        if (
                            result.status_code == 200
                            and result.json().get("role") == "worker"
                        ):
                            app.state.phase = "active"
                    except (httpx.HTTPError, ValueError):
                        pass
            elif child is not None:
                app.state.phase = "draining"
                if child.returncode is None:
                    child.terminate()
                await child.wait()
                child = None
                app.state.phase = "standby"
                log.info("Burst workers drained")
            await asyncio.sleep(1)
    finally:
        if child is not None and child.returncode is None:
            if app.state.phase != "draining":
                with suppress(ProcessLookupError):
                    child.terminate()
            await child.wait()


@asynccontextmanager
async def lifespan(app):
    if (
        os.getenv("OSS_RUNTIME_WORKER_ONLY") != "true"
        or len(os.getenv("RUNTIME_BURST_TOKEN", "")) < 32
    ):
        raise RuntimeError("invalid_burst_role")
    app.state.until = 0.0
    app.state.phase = "standby"
    task = asyncio.create_task(_manage(app))
    try:
        yield
    finally:
        task.cancel()
        with suppress(asyncio.CancelledError):
            await task


async def info(request):
    return JSONResponse({"role": "burst", "phase": request.app.state.phase})


async def activate(request: Request):
    token = os.getenv("RUNTIME_BURST_TOKEN", "")
    auth = request.headers.get("authorization", "")
    if not token or not hmac.compare_digest(
        auth.encode(), ("Bearer " + token).encode()
    ):
        return JSONResponse({"error": "unauthorized"}, status_code=401)
    try:
        data = await request.json()
        seconds = data.get("seconds", LEASE_SECONDS) if isinstance(data, dict) else None
        if type(seconds) is not int or not 10 <= seconds <= 3600:
            raise ValueError
    except (ValueError, UnicodeError):
        return JSONResponse({"error": "invalid_duration"}, status_code=400)
    request.app.state.until = max(request.app.state.until, time.monotonic() + seconds)
    return await info(request)


app = Starlette(
    routes=[Route("/info", info), Route("/capacity/wake", activate, methods=["POST"])],
    lifespan=lifespan,
)


if __name__ == "__main__":
    import argparse

    parser = argparse.ArgumentParser(
        description="Prewarm the single burst replica for a campaign"
    )
    parser.add_argument(
        "--minutes", type=int, required=True, choices=range(1, 61), metavar="1..60"
    )
    args = parser.parse_args()
    deadline = time.monotonic() + 90
    while time.monotonic() < deadline:
        try:
            if wake(args.minutes * 60).get("phase") == "active":
                print("Burst workers ready")
                break
        except httpx.HTTPError:
            pass  # Private networking can report a temporary 502 during cold start.
        time.sleep(2)
    else:
        raise SystemExit("Burst workers did not become ready in 90 seconds")
