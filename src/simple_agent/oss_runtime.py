"""Small LangGraph SDK HTTP surface backed by OSS PostgreSQL checkpoints.

This is an isolated canary entrypoint. The existing ``langgraph dev`` command
does not import it, and no production traffic is routed here by default.
"""

from __future__ import annotations

import asyncio
import copy
import hashlib
import hmac
import json
import os
import re
import threading
import time
from contextlib import asynccontextmanager, closing, nullcontext
from datetime import UTC, datetime
from decimal import Decimal
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit
from uuid import NAMESPACE_URL, UUID, uuid4, uuid5

import httpx
import psycopg
import redis
import redis.asyncio as async_redis
from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    StrictInt,
    ValidationError,
    ValidationInfo,
    field_validator,
)
from psycopg_pool import ConnectionPool
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb
from starlette.applications import Starlette
from starlette.background import BackgroundTask
from starlette.concurrency import run_in_threadpool
from starlette.middleware import Middleware
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.middleware.cors import CORSMiddleware
from starlette.requests import Request
from starlette.responses import JSONResponse, Response, StreamingResponse
from starlette.routing import Route

from simple_agent.admin_graph_v2 import graph as admin_graph
from simple_agent.checkpoint_order import OrderedPostgresSaver
from simple_agent.delivery_segments import split_reply_for_delivery
from simple_agent.managed_graph import graph as agent_graph
from simple_agent.llm_control_plane import resolve_routes, scope_one_pilot_id
from simple_agent.raw_compiler_graph import graph as raw_graph
from simple_agent.tools.payment_tools import send_voice_demo_email
from simple_agent.services import content_changes, replica_storage
from simple_agent.services.channel_console import fastcollect_demo_chat_allowed
from simple_agent.services.identity_policy import (
    FASTCOLLECT_DEMO_CPF,
    FASTCOLLECT_DEMO_WORKFLOW,
)
from simple_agent.services.postgres_session_store import PostgresSessionStore
from simple_agent.services.schema_lock import acquire_bootstrap_lock
from simple_agent.services.portfolio_okf import (
    active_snapshot,
    configured as portfolio_okf_configured,
)

GRAPHS = {"agent": agent_graph, "okf_admin": admin_graph, "raw_compiler": raw_graph}
_RUN_KEY = "oss-runtime:v1"
_RUN_LEASE_SECONDS = 30
_run_workers: list[threading.Thread] = []
_db_pool: ConnectionPool | None = None


def _redis_enabled():
    return os.getenv("OSS_RUNTIME_REDIS_ENABLED") == "true"


def _redis_url():
    url = os.environ["OSS_RUNTIME_REDIS_URL"]
    parsed = urlsplit(url)
    if parsed.scheme not in {"redis", "rediss"} or not parsed.hostname:
        raise ValueError("invalid_redis_url")
    database = int(os.getenv("OSS_RUNTIME_REDIS_DB", "1"))
    if not 0 <= database <= 15:
        raise ValueError("invalid_redis_database")
    query = urlencode(
        [(key, value) for key, value in parse_qsl(parsed.query) if key != "db"]
    )
    return urlunsplit(parsed._replace(path=f"/{database}", query=query))


def _redis():
    return redis.Redis.from_url(
        _redis_url(), decode_responses=True, socket_connect_timeout=2, socket_timeout=2
    )


def _dedicated_db(connect_timeout=10):
    return psycopg.connect(
        os.environ["SESSION_DATABASE_URL"],
        autocommit=True,
        row_factory=dict_row,
        options="-c search_path=langgraph",
        connect_timeout=connect_timeout,
    )


def _db(connect_timeout=10):
    if _db_pool is None:
        return _dedicated_db(connect_timeout)
    return _db_pool.connection(timeout=connect_timeout)


def _json(value):
    if hasattr(value, "model_dump"):
        return value.model_dump(mode="json")
    if isinstance(value, (datetime, UUID)):
        return str(value)
    raise TypeError(type(value).__name__)


def _response(value, status=200):
    return JSONResponse(
        _with_delivery_segments(json.loads(json.dumps(value, default=_json))),
        status_code=status,
    )


def _with_delivery_segments(value):
    """Expose delivery bubbles without changing the persisted LangGraph turn."""
    if isinstance(value, list):
        for item in value:
            _with_delivery_segments(item)
        return value
    if not isinstance(value, dict):
        return value
    messages = value.get("messages")
    if isinstance(messages, list):
        for message in messages:
            if not isinstance(message, dict) or message.get("type") != "ai":
                continue
            content = message.get("content")
            if not isinstance(content, str) or message.get("tool_calls"):
                continue
            existing = message.get("additional_kwargs")
            if (
                isinstance(existing, dict)
                and existing.get("deterministic_reply") is True
            ):
                existing.pop("delivery_segments", None)
                continue
            parts = split_reply_for_delivery(content)
            if len(parts) > 1:
                message["additional_kwargs"] = {
                    **(existing if isinstance(existing, dict) else {}),
                    "delivery_segments": parts,
                }
    if isinstance(value.get("values"), dict):
        _with_delivery_segments(value["values"])
    return value


def _authorized(request: Request) -> bool:
    token = os.getenv("OSS_RUNTIME_API_TOKEN", "")
    supplied = request.headers.get("x-api-key", "")
    return len(token) >= 32 and hmac.compare_digest(token, supplied)


class PortfolioVoiceEmailRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    scope_id: int = Field(gt=1)
    status_only: bool = Field(default=False, strict=True)
    session_id: UUID
    contact_name: str = Field(min_length=1, max_length=100)
    credor: str = Field(min_length=1, max_length=100)
    produto: str = Field(min_length=1, max_length=100)
    valor_divida: str = Field(min_length=1, max_length=64)
    email: str = Field(min_length=3, max_length=254)
    latest_user_message: str = Field(min_length=3, max_length=2000)
    forma_pagamento: str = Field(pattern="^(PIX|BOLETO)$")
    parcelas: int = Field(ge=1, le=10)
    valor_total: Decimal = Field(gt=0, le=1_000_000_000)
    valor_parcela: Decimal | None = Field(default=None, gt=0, le=1_000_000_000)


class DemoProfile(BaseModel):
    model_config = ConfigDict(extra="forbid")

    full_name: str = Field(min_length=3, max_length=120)
    current_amount: Decimal = Field(gt=0, le=10_000_000)
    days_overdue: StrictInt = Field(ge=0, le=3650)
    cpf: str | None = Field(default=None, pattern=r"^\d{11}$")
    phone: str | None = Field(default=None, pattern=r"^\+55[1-9]{2}\d{8,9}$")

    @field_validator("cpf")
    @classmethod
    def valid_cpf(cls, value: str | None, info: ValidationInfo) -> str | None:
        if value is None or (
            value == FASTCOLLECT_DEMO_CPF
            and (info.context or {}).get("fastcollect_demo_cpf") is True
        ):
            return value
        if value == value[0] * 11:
            raise ValueError("invalid_cpf")
        for length in (9, 10):
            total = sum(
                int(digit) * (length + 1 - index)
                for index, digit in enumerate(value[:length])
            )
            if (total * 10 % 11) % 10 != int(value[length]):
                raise ValueError("invalid_cpf")
        return value


async def portfolio_voice_email(request: Request) -> JSONResponse:
    body = bytearray()
    async for chunk in request.stream():
        body.extend(chunk)
        if len(body) > 16_384:
            return _response({"success": False, "error": "payload_too_large"}, 413)
    try:
        payload = PortfolioVoiceEmailRequest.model_validate_json(bytes(body))
    except (ValidationError, ValueError):
        return _response({"success": False, "error": "invalid_request"}, 400)
    try:
        # Leave time for the Playground to return before the 20 s voice timeout.
        async with asyncio.timeout(18):
            result = await run_in_threadpool(
                send_voice_demo_email,
                str(payload.session_id),
                payload.contact_name,
                payload.credor,
                payload.valor_divida,
                payload.email,
                payload.latest_user_message,
                payload.forma_pagamento,
                payload.parcelas,
                payload.valor_total,
                payload.valor_parcela,
                scope_id=payload.scope_id,
                product=payload.produto,
                status_only=payload.status_only,
            )
    except TimeoutError:
        result = {"sent": False, "status": "unknown", "code": "voice_email_timeout"}
    return _response({"success": result.get("sent") is True, **result})


def _assistant(db, assistant_id):
    if assistant_id in GRAPHS:
        row = db.execute(
            """SELECT record FROM langgraph.legacy_assistants
               WHERE graph_id=%s AND record->>'whatsapp_pilot' IS DISTINCT FROM 'true'
               ORDER BY (record->>'version')::integer DESC LIMIT 1""",
            (assistant_id,),
        ).fetchone()
    else:
        try:
            UUID(assistant_id)
        except ValueError:
            return None
        row = db.execute(
            "SELECT record FROM langgraph.legacy_assistants WHERE assistant_id=%s",
            (assistant_id,),
        ).fetchone()
    return row["record"] if row else None


def _thread(db, thread_id):
    row = db.execute(
        """SELECT thread_id,metadata,status,created_at,updated_at
           FROM langgraph.oss_threads WHERE thread_id=%s""",
        (thread_id,),
    ).fetchone()
    if row:
        return row
    return db.execute(
        """SELECT thread_id,metadata,status,created_at,updated_at
           FROM langgraph.legacy_thread_state WHERE thread_id=%s""",
        (thread_id,),
    ).fetchone()


def _state(db, thread_id):
    archived_error = db.execute(
        "SELECT state FROM langgraph.legacy_thread_state WHERE thread_id=%s AND status='error'",
        (thread_id,),
    ).fetchone()
    if archived_error:
        return {
            "values": archived_error["state"],
            "next": [],
            "tasks": [],
            "metadata": {"legacy_status": "error"},
            "created_at": None,
            "checkpoint": {"thread_id": thread_id},
            "parent_checkpoint": None,
        }
    graph = copy.copy(agent_graph)
    graph.checkpointer = OrderedPostgresSaver(db)
    snapshot = graph.get_state({"configurable": {"thread_id": thread_id}})
    return {
        "values": snapshot.values,
        "next": list(snapshot.next),
        "tasks": list(snapshot.tasks),
        "metadata": snapshot.metadata,
        "created_at": snapshot.created_at,
        "checkpoint": snapshot.config.get("configurable", {}),
        "parent_checkpoint": (snapshot.parent_config or {}).get("configurable"),
    }


def _setup():
    if os.getenv("SESSION_BACKEND") != "postgres":
        raise RuntimeError("postgres_backend_required")
    if (
        not replica_storage.worker_only()
        and len(os.getenv("OSS_RUNTIME_API_TOKEN", "")) < 32
    ):
        raise RuntimeError("oss_runtime_token_required")
    if os.getenv("LANGGRAPH_STRICT_MSGPACK") != "true":
        raise RuntimeError("strict_serialization_required")
    if replica_storage.worker_only():
        # Only the volume owner migrates. Waking during a campaign must not take DDL locks.
        with _dedicated_db() as db:
            db.execute(
                "SELECT write_seq,legacy_order_id FROM langgraph.checkpoints LIMIT 0"
            )
            db.execute(
                "SELECT admission_seq,queue_channel,executor_service FROM langgraph.oss_runs LIMIT 0"
            )
        return
    with _dedicated_db() as db:
        acquire_bootstrap_lock(db)
        db.execute("CREATE SCHEMA IF NOT EXISTS langgraph")
        db.execute(
            """CREATE TABLE IF NOT EXISTS langgraph.legacy_assistants (
                assistant_id uuid PRIMARY KEY,
                graph_id text NOT NULL,
                record jsonb NOT NULL,
                source_sha256 text NOT NULL,
                imported_at timestamptz NOT NULL DEFAULT now(),
                hostname text NOT NULL
            )"""
        )
        db.execute(
            """CREATE TABLE IF NOT EXISTS langgraph.oss_assistant_versions (
                assistant_id uuid NOT NULL,
                version integer NOT NULL,
                record jsonb NOT NULL,
                created_at timestamptz NOT NULL DEFAULT now(),
                hostname text NOT NULL,
                PRIMARY KEY (assistant_id, version)
            )"""
        )
        content_changes.setup(db)
        db.execute(
            """CREATE TABLE IF NOT EXISTS langgraph.legacy_thread_state (
                thread_id text PRIMARY KEY,
                status text NOT NULL,
                metadata jsonb NOT NULL,
                state jsonb NOT NULL,
                created_at timestamptz,
                updated_at timestamptz,
                state_updated_at timestamptz,
                source_sha256 text NOT NULL,
                imported_at timestamptz NOT NULL DEFAULT now(),
                hostname text NOT NULL
            )"""
        )
        db.execute(
            """CREATE TABLE IF NOT EXISTS langgraph.oss_threads (
                thread_id uuid PRIMARY KEY,
                metadata jsonb NOT NULL DEFAULT '{}'::jsonb,
                instruction_snapshot jsonb,
                status text NOT NULL DEFAULT 'idle',
                created_at timestamptz NOT NULL DEFAULT now(),
                updated_at timestamptz NOT NULL DEFAULT now()
            )"""
        )
        db.execute(
            "ALTER TABLE langgraph.oss_threads ADD COLUMN IF NOT EXISTS instruction_snapshot jsonb"
        )
        db.execute(
            """CREATE TABLE IF NOT EXISTS langgraph.oss_runs (
                run_id uuid PRIMARY KEY,
                thread_id uuid,
                assistant_id text NOT NULL,
                input jsonb NOT NULL,
                status text NOT NULL DEFAULT 'queued'
                  CHECK (status IN ('queued','running','succeeded','failed','cancelled')),
                result jsonb,
                cancel_requested boolean NOT NULL DEFAULT false,
                lease_expires_at timestamptz,
                error_code text,
                created_at timestamptz NOT NULL DEFAULT now(),
                updated_at timestamptz NOT NULL DEFAULT now()
            )"""
        )
        db.execute(
            "ALTER TABLE langgraph.oss_runs ADD COLUMN IF NOT EXISTS lease_expires_at timestamptz"
        )
        db.execute(
            "ALTER TABLE langgraph.oss_runs ADD COLUMN IF NOT EXISTS error_code text"
        )
        db.execute(
            """CREATE INDEX IF NOT EXISTS oss_runs_queued_idx
               ON langgraph.oss_runs(created_at) WHERE status='queued'"""
        )
        db.execute(
            """CREATE INDEX IF NOT EXISTS oss_runs_running_lease_idx
               ON langgraph.oss_runs(lease_expires_at) WHERE status='running'"""
        )
        db.execute(
            "ALTER TABLE langgraph.oss_runs ADD COLUMN IF NOT EXISTS started_at timestamptz"
        )
        db.execute(
            """CREATE INDEX IF NOT EXISTS oss_runs_thread_pending_idx
               ON langgraph.oss_runs(thread_id,created_at,run_id)
               WHERE status IN ('queued','running')"""
        )
        # Older queued rows retain their previous FIFO ordering, ahead of new admissions.
        db.execute("CREATE SEQUENCE IF NOT EXISTS langgraph.oss_run_admission_seq")
        db.execute(
            "ALTER TABLE langgraph.oss_runs ADD COLUMN IF NOT EXISTS admission_seq bigint"
        )
        db.execute("""CREATE INDEX IF NOT EXISTS oss_runs_admission_idx
                      ON langgraph.oss_runs(COALESCE(admission_seq,0),created_at,run_id)
                      WHERE status='queued'""")
        db.execute("""ALTER TABLE langgraph.oss_runs
                         ADD COLUMN IF NOT EXISTS queue_channel text NOT NULL DEFAULT 'web',
                         ADD COLUMN IF NOT EXISTS queue_scope text,
                         ADD COLUMN IF NOT EXISTS executor_service text""")
        db.execute("""CREATE TABLE IF NOT EXISTS langgraph.oss_queue_turns (
                         channel text NOT NULL, scope text NOT NULL,
                         last_claim bigint NOT NULL, PRIMARY KEY(channel, scope))""")
        db.execute("CREATE SEQUENCE IF NOT EXISTS langgraph.oss_claim_seq")
        OrderedPostgresSaver(db).setup()


async def info(_request):
    if _redis_enabled() and (
        not _run_workers or not all(w.is_alive() for w in _run_workers)
    ):
        return _response({"detail": "worker_unavailable"}, 503)

    def ready():
        with _db(connect_timeout=2) as db:
            db.execute("SELECT 1")
        if replica_storage.worker_only():
            replica_storage.check_origin()
        if _redis_enabled():
            client = _redis()
            try:
                client.ping()
            finally:
                client.close()

    try:
        await run_in_threadpool(ready)
    except (psycopg.Error, redis.RedisError, OSError, ValueError):
        return _response({"detail": "dependency_unavailable"}, 503)
    worker = replica_storage.worker_only()
    return _response(
        {
            "graphs": ["agent"] if worker else list(GRAPHS),
            "version": "oss-canary",
            "role": "worker" if worker else "api",
            "shared_storage": worker,
            "idempotent_runs_wait": _redis_enabled() and not worker,
        }
    )


async def assistant_get(request):
    with _db() as db:
        record = _assistant(db, request.path_params["assistant_id"])
    return _response(record) if record else _response({"detail": "not_found"}, 404)


def _save_assistant_version(db, request, record, previous=None):
    # Keep attribution in the immutable history only, outside the assistant and LLM.
    before = (previous or {}).get("context") or {}
    after = record.get("context") or {}
    audit = {
        "changed_fields": [
            key for key in _INSTRUCTION_FIELDS if before.get(key) != after.get(key)
        ],
    }
    seal = request.headers.get("x-zerai-version-author")
    if seal:
        # Only the issuing server can authenticate and read the operator identity.
        audit["seal"] = seal
    db.execute(
        """INSERT INTO langgraph.oss_assistant_versions
           (assistant_id,version,record,hostname) VALUES (%s,%s,%s,%s)""",
        (
            record["assistant_id"],
            record["version"],
            Jsonb({**record, "version_audit": audit}),
            os.uname().nodename,
        ),
    )


async def assistant_create(request):
    if len(request.headers.get("x-zerai-version-author", "")) > 2048:
        return _response({"detail": "invalid_request"}, 400)
    body = await request.json()
    if not isinstance(body, dict) or set(body) - {
        "graph_id",
        "name",
        "description",
        "config",
        "context",
        "metadata",
    }:
        return _response({"detail": "invalid_request"}, 400)
    metadata = body.get("metadata")
    context = body.get("context")
    if (
        body.get("graph_id") != "agent"
        or not isinstance(body.get("name"), str)
        or not 1 <= len(body["name"].strip()) <= 200
        or not isinstance(metadata, dict)
        or set(metadata) != {"zerai_scope_id", "zerai_tenant_id"}
        or not isinstance(metadata.get("zerai_scope_id"), str)
        or not re.fullmatch(r"[1-9]\d{0,17}", metadata["zerai_scope_id"])
        or not isinstance(metadata.get("zerai_tenant_id"), str)
        or not isinstance(context, dict)
        or context.get("portfolio_context")
        != {
            "scope_id": metadata["zerai_scope_id"],
            "tenant_id": metadata["zerai_tenant_id"],
        }
        or not isinstance(context.get("agent_profile"), dict)
        or not isinstance(context["agent_profile"].get("name"), str)
        or not context["agent_profile"]["name"].strip()
        or not isinstance(context.get("allowed_tools"), list)
        or any(not isinstance(tool, str) for tool in context["allowed_tools"])
        or not isinstance(body.get("config", {}), dict)
        or not isinstance(body.get("description", ""), str)
    ):
        return _response({"detail": "invalid_request"}, 400)
    try:
        UUID(metadata["zerai_tenant_id"])
    except ValueError:
        return _response({"detail": "invalid_request"}, 400)
    pilot_id = None
    if metadata["zerai_scope_id"] == "1":
        pilot_id = scope_one_pilot_id(metadata["zerai_tenant_id"])
        if not pilot_id or not all(
            isinstance(context.get(field), str) and context[field].strip()
            for field in _INSTRUCTION_FIELDS
        ):
            return _response({"detail": "invalid_request"}, 400)
    with _db() as db, db.transaction():
        db.execute(
            "SELECT pg_advisory_xact_lock(hashtext(%s))",
            (f"assistant:{metadata['zerai_tenant_id']}:{metadata['zerai_scope_id']}",),
        )
        existing = db.execute(
            """SELECT record FROM langgraph.legacy_assistants
               WHERE graph_id='agent' AND record->'metadata' @> %s""",
            (Jsonb(metadata),),
        ).fetchall()
        if len(existing) > 1:
            return _response({"detail": "assistant_provisioning_ambiguous"}, 409)
        if existing:
            if pilot_id and (
                existing[0]["record"]["assistant_id"] != pilot_id
                or not existing[0]["record"].get("whatsapp_pilot")
            ):
                return _response({"detail": "pilot_assistant_conflict"}, 409)
            return _response(existing[0]["record"])
        if pilot_id and _assistant(db, pilot_id):
            return _response({"detail": "pilot_assistant_conflict"}, 409)
        now = datetime.now(UTC).isoformat()
        record = {
            "assistant_id": pilot_id or str(uuid4()),
            **({"whatsapp_pilot": True} if pilot_id else {}),
            "graph_id": "agent",
            "version": 1,
            "name": body["name"].strip(),
            "description": body.get("description", ""),
            "config": body.get("config", {}),
            "context": context,
            "metadata": metadata,
            "created_at": now,
            "updated_at": now,
        }
        source_sha256 = hashlib.sha256(
            json.dumps(body, sort_keys=True, ensure_ascii=False).encode()
        ).hexdigest()
        db.execute(
            """INSERT INTO langgraph.legacy_assistants
               (assistant_id,graph_id,record,source_sha256,hostname)
               VALUES (%s,%s,%s,%s,%s)""",
            (
                record["assistant_id"],
                "agent",
                Jsonb(record),
                source_sha256,
                os.uname().nodename,
            ),
        )
        _save_assistant_version(db, request, record)
    return _response(record)


async def assistant_update(request):
    if len(request.headers.get("x-zerai-version-author", "")) > 2048:
        return _response({"detail": "invalid_request"}, 400)
    body = await request.json()
    allowed = {
        "context",
        "config",
        "metadata",
        "name",
        "description",
        "expected_version",
    }
    if not isinstance(body, dict) or any(key not in allowed for key in body):
        return _response({"detail": "invalid_request"}, 400)
    if any(
        key in body and not isinstance(body[key], dict)
        for key in ("context", "config", "metadata")
    ):
        return _response({"detail": "invalid_request"}, 400)
    if any(
        key in body and not isinstance(body[key], str)
        for key in ("name", "description")
    ):
        return _response({"detail": "invalid_request"}, 400)
    if "expected_version" in body and (
        type(body["expected_version"]) is not int or body["expected_version"] < 1
    ):
        return _response({"detail": "invalid_request"}, 400)
    assistant_id = request.path_params["assistant_id"]
    with _db() as db, db.transaction():
        row = db.execute(
            "SELECT record FROM langgraph.legacy_assistants WHERE assistant_id=%s FOR UPDATE",
            (assistant_id,),
        ).fetchone()
        if not row:
            return _response({"detail": "not_found"}, 404)
        previous = row["record"]
        if (
            "expected_version" in body
            and previous["version"] != body["expected_version"]
        ):
            return _response({"detail": "version_conflict"}, 409)
        record = {
            **previous,
            **{key: value for key, value in body.items() if key != "expected_version"},
        }
        if previous.get("whatsapp_pilot"):
            # First pilot is a frozen copy. Never repurpose an in-flight binding.
            return _response({"detail": "pilot_assistant_conflict"}, 409)
        _commit_assistant(db, request, previous, record)
    return _response(record)


def _commit_assistant(db, request, previous, record):
    assistant_id = previous["assistant_id"]
    record["version"] = previous["version"] + 1
    record["updated_at"] = datetime.now(UTC).isoformat()
    db.execute(
        """INSERT INTO langgraph.oss_assistant_versions
           (assistant_id,version,record,created_at,hostname)
           VALUES (%s,%s,%s,%s,%s) ON CONFLICT DO NOTHING""",
        (
            assistant_id,
            previous["version"],
            Jsonb(previous),
            previous.get("updated_at")
            or previous.get("created_at")
            or datetime.now(UTC),
            os.uname().nodename,
        ),
    )
    db.execute(
        "UPDATE langgraph.legacy_assistants SET record=%s WHERE assistant_id=%s",
        (Jsonb(record), assistant_id),
    )
    _save_assistant_version(db, request, record, previous)


def _content_transaction(request, assistant_id, data):
    with _db(connect_timeout=2) as db, db.transaction():
        db.execute("SET LOCAL lock_timeout='1500ms'")
        db.execute("SET LOCAL statement_timeout='5000ms'")

        def save(previous, context):
            _commit_assistant(db, request, previous, {**previous, "context": context})

        return content_changes.process(db, assistant_id, data, _state, save)


async def assistant_content_changes(request):
    if not content_changes.enabled():
        return _response({"detail": "not_found"}, 404)
    if (
        "origin" in request.headers
        or "x-scope-id" in request.headers
        or request.url.query
    ):
        return _response({"detail": "invalid_session"}, 403)
    assistant_id = request.path_params["assistant_id"]
    data = None
    try:
        if str(UUID(assistant_id)) != assistant_id:
            raise ValueError
        if request.method == "POST":
            if (
                request.headers.get("content-type", "").split(";")[0].strip()
                != "application/json"
            ):
                raise ValueError
            raw = bytearray()
            async for chunk in request.stream():
                if len(raw) + len(chunk) > 65536:
                    return _response({"detail": "invalid_request"}, 413)
                raw.extend(chunk)
            data = json.loads(raw)
            content_changes.validate(
                data, request.headers.get("x-zerai-version-author", "")
            )
        return _response(
            await run_in_threadpool(_content_transaction, request, assistant_id, data)
        )
    except content_changes.Refused as exc:
        return _response({"detail": str(exc)}, exc.status)
    except (ValueError, RecursionError):
        return _response({"detail": "invalid_request"}, 400)
    except psycopg.errors.LockNotAvailable:
        return _response({"detail": "change_in_progress"}, 409)
    except psycopg.Error:
        return _response({"detail": "change_unconfirmed"}, 503)


async def assistant_versions(request):
    body = await request.json()
    if not isinstance(body, dict):
        return _response({"detail": "invalid_request"}, 400)
    limit, offset = body.get("limit", 20), body.get("offset", 0)
    if (
        type(limit) is not int
        or not 1 <= limit <= 50
        or type(offset) is not int
        or offset < 0
    ):
        return _response({"detail": "invalid_request"}, 400)
    assistant_id = request.path_params["assistant_id"]
    try:
        UUID(assistant_id)
    except ValueError:
        return _response({"detail": "not_found"}, 404)
    with _db() as db:
        rows = db.execute(
            """WITH versions AS (
                 SELECT record,created_at FROM langgraph.oss_assistant_versions
                 WHERE assistant_id=%s
                 UNION ALL
                 SELECT a.record,COALESCE((a.record->>'updated_at')::timestamptz,a.imported_at)
                 FROM langgraph.legacy_assistants a WHERE a.assistant_id=%s
                   AND NOT EXISTS (
                     SELECT 1 FROM langgraph.oss_assistant_versions v
                     WHERE v.assistant_id=a.assistant_id
                       AND v.version=(a.record->>'version')::integer
                   )
               ) SELECT record,created_at FROM versions
               ORDER BY (record->>'version')::integer DESC LIMIT %s OFFSET %s""",
            (assistant_id, assistant_id, limit, offset),
        ).fetchall()
    return _response(
        [{**row["record"], "created_at": row["created_at"]} for row in rows]
    )


async def assistant_search(request):
    body = await request.json()
    if not isinstance(body, dict):
        return _response({"detail": "invalid_request"}, 400)
    limit, offset = body.get("limit", 20), body.get("offset", 0)
    metadata = body.get("metadata")
    if (
        type(limit) is not int
        or not 1 <= limit <= 100
        or type(offset) is not int
        or offset < 0
        or (metadata is not None and not isinstance(metadata, dict))
    ):
        return _response({"detail": "invalid_request"}, 400)
    with _db() as db:
        rows = db.execute(
            """SELECT record FROM langgraph.legacy_assistants
               WHERE (%s::text IS NULL OR graph_id=%s)
                 AND (%s::jsonb IS NULL OR record->'metadata' @> %s::jsonb)
               ORDER BY (record->>'updated_at') DESC LIMIT %s OFFSET %s""",
            (
                body.get("graph_id"),
                body.get("graph_id"),
                Jsonb(metadata) if metadata is not None else None,
                Jsonb(metadata) if metadata is not None else None,
                limit,
                offset,
            ),
        ).fetchall()
    return _response([row["record"] for row in rows])


async def thread_create(request):
    body = await request.json()
    try:
        thread_id = str(UUID(body.get("thread_id") or str(uuid4())))
    except ValueError:
        return _response({"detail": "invalid_thread_id"}, 400)
    metadata = body.get("metadata") or {}
    if not isinstance(metadata, dict):
        return _response({"detail": "invalid_metadata"}, 400)
    profile = None
    scope = None
    snapshot_id = ""
    if "demo_profile" in body:
        if not re.fullmatch(
            r"[a-f0-9]{32}", str(metadata.get("demo_session_id", ""))
        ) or not isinstance(metadata.get("assistant_id"), str):
            return _response({"detail": "invalid_demo_metadata"}, 400)
        if (
            "name_provided_before_chat" in metadata
            and metadata["name_provided_before_chat"] is not True
        ):
            return _response({"detail": "invalid_demo_metadata"}, 400)
        with _db() as db:
            assistant = _assistant(db, metadata["assistant_id"])
        context = assistant.get("context", {}) if assistant else {}
        scope = context.get("portfolio_context") if isinstance(context, dict) else None
        if (
            not isinstance(scope, dict)
            or not str(scope.get("scope_id", "")).isdigit()
            or int(scope["scope_id"]) <= 1
            or str(scope.get("scope_id")) != metadata.get("zerai_scope_id")
            or not isinstance(scope.get("tenant_id"), str)
            or not scope["tenant_id"].strip()
        ):
            return _response({"detail": "invalid_demo_scope"}, 400)
        raw_profile = body["demo_profile"]
        workflow = context.get("active_workflow")
        demo_enabled = os.getenv("FASTCOLLECT_WEB_DEMO_ENABLED")
        demo_workflow = (
            demo_enabled.strip().casefold() == "true"
            if demo_enabled is not None
            else isinstance(workflow, str)
            and workflow.strip().partition("\n")[0].rstrip()
            == FASTCOLLECT_DEMO_WORKFLOW
        )
        authenticated_fastcollect_demo = (
            str(scope["scope_id"]) == "5"
            and isinstance(raw_profile, dict)
            and (demo_workflow or raw_profile.get("cpf") == FASTCOLLECT_DEMO_CPF)
            and await fastcollect_demo_chat_allowed(
                request.headers.get("x-zerai-demo-chat-authorization", ""),
                metadata["assistant_id"],
            )
        )
        demo_cpf_step = demo_workflow and authenticated_fastcollect_demo
        try:
            profile = DemoProfile.model_validate(
                raw_profile,
                context={"fastcollect_demo_cpf": authenticated_fastcollect_demo},
            )
        except ValidationError:
            return _response({"detail": "invalid_demo_profile"}, 400)
        if not demo_cpf_step and portfolio_okf_configured():
            try:
                snapshot_id = active_snapshot(
                    int(scope["scope_id"]), scope["tenant_id"]
                )
            except (ValueError, OSError, KeyError):
                return _response({"detail": "demo_okf_unavailable"}, 503)
    elif "name_provided_before_chat" in metadata:
        return _response({"detail": "invalid_demo_metadata"}, 400)
    with _db() as db:
        existing = _thread(db, thread_id)
        if existing:
            if body.get("if_exists") == "do_nothing":
                if profile is not None:
                    if existing.get("metadata") != metadata:
                        return _response({"detail": "thread_metadata_mismatch"}, 409)
                    try:
                        PostgresSessionStore().ensure_portfolio(
                            thread_id,
                            int(scope["scope_id"]),
                            scope["tenant_id"],
                            snapshot_id=snapshot_id,
                            demo_profile=profile.model_dump(
                                mode="json", exclude_none=True
                            ),
                            name_provided=metadata.get("name_provided_before_chat")
                            is True,
                            authenticated_fastcollect_demo=authenticated_fastcollect_demo,
                            demo_cpf_step=demo_cpf_step,
                        )
                    except (ValueError, OSError, KeyError):
                        return _response({"detail": "demo_fixture_unavailable"}, 503)
                return _response(existing)
            return _response({"detail": "thread_exists"}, 409)
        row = db.execute(
            """INSERT INTO langgraph.oss_threads (thread_id,metadata)
               VALUES (%s,%s) RETURNING thread_id,metadata,status,created_at,updated_at""",
            (thread_id, Jsonb(metadata)),
        ).fetchone()
    if profile is not None:
        try:
            PostgresSessionStore().ensure_portfolio(
                thread_id,
                int(scope["scope_id"]),
                scope["tenant_id"],
                snapshot_id=snapshot_id,
                demo_profile=profile.model_dump(mode="json", exclude_none=True),
                name_provided=metadata.get("name_provided_before_chat") is True,
                authenticated_fastcollect_demo=authenticated_fastcollect_demo,
                demo_cpf_step=demo_cpf_step,
            )
        except (ValueError, OSError, KeyError):
            return _response({"detail": "demo_fixture_unavailable"}, 503)
    return _response(row)


async def thread_get(request):
    try:
        with _db() as db:
            row = _thread(db, request.path_params["thread_id"])
    except psycopg.OperationalError:
        return _response({"detail": "dependency_unavailable"}, 503)
    return _response(row) if row else _response({"detail": "not_found"}, 404)


async def thread_delete(request):
    thread_id = request.path_params["thread_id"]

    def remove():
        with _db() as db:
            row = db.execute(
                "SELECT 1 FROM langgraph.oss_threads WHERE thread_id=%s", (thread_id,)
            ).fetchone()
            if not row:
                return False
            if (
                _redis_enabled()
                and db.execute(
                    """SELECT 1 FROM langgraph.oss_runs
                   WHERE thread_id=%s AND status IN ('queued','running') LIMIT 1""",
                    (thread_id,),
                ).fetchone()
            ):
                return "busy"
            OrderedPostgresSaver(db).delete_thread(thread_id)
            db.execute(
                "DELETE FROM langgraph.oss_threads WHERE thread_id=%s", (thread_id,)
            )
            return True

    result = await run_in_threadpool(remove)
    if result == "busy":
        return _response({"detail": "thread_busy"}, 409)
    return (
        Response(status_code=204)
        if result
        else _response({"detail": "not_found_or_legacy"}, 404)
    )


async def thread_search(request):
    body = await request.json()
    metadata = body.get("metadata") or {}
    if not isinstance(metadata, dict):
        return _response({"detail": "invalid_metadata"}, 400)
    limit = min(max(int(body.get("limit", 20)), 1), 1000)
    offset = max(int(body.get("offset", 0)), 0)
    with _db() as db:
        rows = db.execute(
            """SELECT thread_id::text,metadata,status,created_at,updated_at,
                      NULL::jsonb AS values
                 FROM langgraph.oss_threads WHERE metadata @> %s
               UNION ALL
               SELECT thread_id,metadata,status,created_at,updated_at,state AS values
                 FROM langgraph.legacy_thread_state WHERE metadata @> %s
               ORDER BY updated_at DESC LIMIT %s OFFSET %s""",
            (Jsonb(metadata), Jsonb(metadata), limit, offset),
        ).fetchall()
        for row in rows:
            if row["values"] is None:
                row["values"] = _state(db, str(row["thread_id"]))["values"]
    return _response(rows)


async def thread_state(request):
    def read():
        with _db() as db:
            if not _thread(db, request.path_params["thread_id"]):
                return None
            return _state(db, request.path_params["thread_id"])

    value = await run_in_threadpool(read)
    return (
        _response(value)
        if value is not None
        else _response({"detail": "not_found"}, 404)
    )


async def thread_history(request):
    body = await request.json()

    def read():
        with _db() as db:
            if not _thread(db, request.path_params["thread_id"]):
                return None
            error = db.execute(
                "SELECT 1 FROM langgraph.legacy_thread_state WHERE thread_id=%s AND status='error'",
                (request.path_params["thread_id"],),
            ).fetchone()
            if error:
                return [_state(db, request.path_params["thread_id"])]
            graph = copy.copy(agent_graph)
            graph.checkpointer = OrderedPostgresSaver(db)
            limit = min(max(int(body.get("limit", 10)), 1), 100)
            return [
                {
                    "values": item.values,
                    "next": list(item.next),
                    "tasks": list(item.tasks),
                    "metadata": item.metadata,
                    "created_at": item.created_at,
                    "checkpoint": item.config.get("configurable", {}),
                    "parent_checkpoint": (item.parent_config or {}).get("configurable"),
                }
                for item in graph.get_state_history(
                    {"configurable": {"thread_id": request.path_params["thread_id"]}},
                    limit=limit,
                )
            ]

    value = await run_in_threadpool(read)
    return (
        _response(value)
        if value is not None
        else _response({"detail": "not_found"}, 404)
    )


_INSTRUCTION_FIELDS = ("system_prompt", "agent_instructions", "active_workflow")


def _pinned_instruction_context(db, thread_id, context):
    """Pin only instructions; identity, tools, LLM and OKF keep their own contracts."""
    row = db.execute(
        "SELECT instruction_snapshot FROM langgraph.oss_threads WHERE thread_id=%s",
        (thread_id,),
    ).fetchone()
    if row is None:  # Imported legacy thread.
        return context
    if row["instruction_snapshot"] is not None:
        return {**context, **row["instruction_snapshot"]}
    snapshot = {
        key: context[key]
        for key in _INSTRUCTION_FIELDS
        if isinstance(context.get(key), str)
    }
    if not snapshot:
        return context
    row = db.execute(
        """UPDATE langgraph.oss_threads
           SET instruction_snapshot=%s
           WHERE thread_id=%s RETURNING instruction_snapshot""",
        (Jsonb(snapshot), thread_id),
    ).fetchone()
    return {**context, **row["instruction_snapshot"]}


def _pilot_tenant(assistant):
    metadata = assistant.get("metadata") or {}
    context = assistant.get("context") or {}
    tenant = metadata.get("zerai_tenant_id")
    if (
        not assistant.get("whatsapp_pilot")
        or metadata.get("zerai_scope_id") != "1"
        or not tenant
        or scope_one_pilot_id(tenant) != assistant["assistant_id"]
        or context.get("portfolio_context") != {"scope_id": "1", "tenant_id": tenant}
        or os.getenv("CHANNELS_LLM_CONTROL_ENABLED") != "true"
        or not isinstance(context.get("allowed_tools"), list)
    ):
        raise ValueError("pilot_scope_mismatch")
    return tenant


def _pilot_preflight(assistant_id):
    with _db() as db:
        assistant = _assistant(db, assistant_id)
    if not assistant or assistant_id != assistant.get("assistant_id"):
        raise ValueError("pilot_scope_mismatch")
    tenant = _pilot_tenant(assistant)
    if (
        not _redis_enabled()
        or not portfolio_okf_configured()
        or not active_snapshot(1, tenant)
    ):
        raise ValueError("pilot_not_ready")
    resolve_routes(assistant["context"], assistant_id)
    return {"scope_id": 1, "tenant_id": tenant, "assistant_id": assistant_id}


async def pilot_preflight(request):
    try:
        result = await run_in_threadpool(
            _pilot_preflight, request.path_params["assistant_id"]
        )
    except (ValueError, OSError, RuntimeError, KeyError, httpx.HTTPError):
        return _response({"detail": "pilot_not_ready"}, 409)
    return _response(result)


def _prepare_pilot(assistant, thread_id, prior):
    if not assistant.get("whatsapp_pilot"):
        if (
            prior.get("channel") == "whatsapp"
            and str(prior.get("scope_id")) == "1"
            and scope_one_pilot_id(prior.get("tenant_id"))
        ):
            raise ValueError("pilot_scope_mismatch")
        return
    tenant = _pilot_tenant(assistant)
    if (
        not thread_id
        or prior.get("channel") != "whatsapp"
        or str(prior.get("scope_id")) != "1"
        or prior.get("tenant_id") != tenant
    ):
        raise ValueError("pilot_scope_mismatch")
    # Only resolve the portfolio bundle on the first turn. Never inherit the global OKF.
    snapshot = None
    if not prior.get("assistant_id"):
        if not portfolio_okf_configured() or not (
            snapshot := active_snapshot(1, tenant)
        ):
            raise ValueError("pilot_okf_unavailable")
    PostgresSessionStore().ensure_portfolio(
        thread_id, 1, tenant, snapshot_id=snapshot, whatsapp_pilot=True
    )


def _run(assistant_id, input_value, thread_id=None, stream=False, *, connection=None):
    with nullcontext(connection) if connection is not None else _db() as db:
        assistant = _assistant(db, assistant_id)
        if not assistant:
            raise ValueError("assistant_not_found")
        graph_id = assistant["graph_id"]
        if replica_storage.worker_only() and graph_id != "agent":
            raise PermissionError("worker_graph_forbidden")
        if thread_id:
            thread = _thread(db, thread_id)
            if not thread:
                raise ValueError("thread_not_found")
            if thread["status"] == "error":
                raise ValueError("archived_error_thread")
            prior = thread["metadata"]
            if prior.get("assistant_id") not in (None, assistant["assistant_id"]):
                raise ValueError("assistant_mismatch")
            if prior.get("graph_id") not in (None, graph_id):
                raise ValueError("graph_mismatch")
            if not db.execute(
                "SELECT pg_try_advisory_lock(hashtext(%s)) AS locked", (thread_id,)
            ).fetchone()["locked"]:
                raise ValueError("thread_busy")
        try:
            if graph_id == "agent":
                _prepare_pilot(assistant, thread_id, prior if thread_id else {})
            graph = copy.copy(GRAPHS[graph_id])
            config = assistant.get("config") or {}
            if thread_id:
                graph.checkpointer = OrderedPostgresSaver(db)
                config = {
                    **config,
                    "configurable": {
                        **config.get("configurable", {}),
                        "thread_id": thread_id,
                    },
                }
                db.execute(
                    """UPDATE langgraph.oss_threads SET
                       metadata=metadata || %s,updated_at=now()
                       WHERE thread_id=%s""",
                    (
                        Jsonb(
                            {
                                "assistant_id": assistant["assistant_id"],
                                "graph_id": graph_id,
                            }
                        ),
                        thread_id,
                    ),
                )
            context = assistant.get("context") or {}
            if graph_id == "agent" and thread_id:
                context = _pinned_instruction_context(db, thread_id, context)
            if (
                graph_id == "agent"
                and os.getenv("CHANNELS_LLM_CONTROL_ENABLED") == "true"
            ):
                context = {
                    **context,
                    "_runtime_llm_routes": resolve_routes(
                        context, assistant["assistant_id"]
                    ),
                }
            kwargs = {"context": context}
            if stream:
                yield from graph.stream(
                    input_value, config, stream_mode=["messages", "values"], **kwargs
                )
            else:
                yield graph.invoke(input_value, config, **kwargs)
        finally:
            if thread_id:
                db.execute("SELECT pg_advisory_unlock(hashtext(%s))", (thread_id,))


def _run_channel(run_id):
    return f"{_RUN_KEY}:events:{run_id}"


class IdempotencyConflict(ValueError):
    pass


def _enqueue_run(run_id, assistant_id, input_value, thread_id, client, keyed=False):
    with _db() as db, db.transaction():
        if thread_id:
            # Serialize admission to the same thread before assigning its place in the queue.
            db.execute(
                "SELECT pg_advisory_xact_lock(hashtextextended(%s, 3))", (thread_id,)
            )
        inserted = db.execute(
            """INSERT INTO langgraph.oss_runs(run_id,thread_id,assistant_id,input,created_at,admission_seq,
                                              queue_channel,queue_scope)
               SELECT %s,%s,%s,%s,clock_timestamp(),nextval('langgraph.oss_run_admission_seq'),
                      CASE WHEN %s THEN 'whatsapp'
                           WHEN %s THEN 'system'
                           WHEN (SELECT metadata->>'channel' FROM langgraph.oss_threads
                                 WHERE thread_id=%s)='whatsapp' THEN 'whatsapp' ELSE 'web' END,
                      (SELECT record #>> '{context,portfolio_context,scope_id}'
                       FROM langgraph.legacy_assistants WHERE assistant_id::text=%s)
               ON CONFLICT (run_id) DO NOTHING""",
            (
                run_id,
                thread_id,
                assistant_id,
                Jsonb(input_value),
                assistant_id == "okf_admin"
                and input_value.get("operation") == "ensure_whatsapp_session",
                assistant_id in {"raw_compiler", "okf_admin"},
                thread_id,
                assistant_id,
            ),
        )
        if inserted.rowcount == 0:
            if (
                keyed
                and db.execute(
                    """SELECT 1 FROM langgraph.oss_runs
                   WHERE run_id=%s AND thread_id=%s AND assistant_id=%s AND input=%s""",
                    (run_id, thread_id, assistant_id, Jsonb(input_value)),
                ).fetchone()
            ):
                return run_id
            raise IdempotencyConflict()
    # The queue contains only wake-up signals. PostgreSQL owns the run input.
    try:
        client.lpush(f"{_RUN_KEY}:wake", "1")
    except redis.RedisError:
        pass  # The worker also polls PostgreSQL after a bounded timeout.
    return run_id


def _run_row(run_id):
    with _db() as db:
        return db.execute(
            """SELECT run_id::text,status,result,cancel_requested,error_code
               FROM langgraph.oss_runs WHERE run_id=%s""",
            (run_id,),
        ).fetchone()


def _expire_runs():
    # A lost worker may have completed an external action. Fail the run; never replay it.
    with _db() as db:
        return db.execute(
            """UPDATE langgraph.oss_runs
               SET status='failed',error_code='worker_lost',updated_at=now()
               WHERE status='running'
                 AND (lease_expires_at IS NULL OR lease_expires_at <= now())
                 AND pg_try_advisory_xact_lock(hashtextextended(run_id::text, 2))
               RETURNING run_id::text"""
        ).fetchall()


def _claim_run(db, assistant_ids=None):
    with db.transaction():
        fair = os.getenv("OSS_RUNTIME_FAIR_QUEUE_ENABLED") == "true"
        joins, priority = "", ""
        if fair:
            # Serialize the small scheduling decision across replicas, never the execution.
            db.execute("SELECT pg_advisory_xact_lock(710432, 1)")
            joins = """
                LEFT JOIN (SELECT queue_channel, count(*) n FROM langgraph.oss_runs
                           WHERE status='running' GROUP BY 1) c ON c.queue_channel=q.queue_channel
                LEFT JOIN (SELECT queue_channel, coalesce(queue_scope,assistant_id) scope, count(*) n
                           FROM langgraph.oss_runs WHERE status='running' GROUP BY 1,2) p
                       ON p.queue_channel=q.queue_channel AND p.scope=coalesce(q.queue_scope,q.assistant_id)
                LEFT JOIN langgraph.oss_queue_turns ct ON ct.channel=q.queue_channel AND ct.scope=''
                LEFT JOIN langgraph.oss_queue_turns pt ON pt.channel=q.queue_channel
                       AND pt.scope=coalesce(q.queue_scope,q.assistant_id)
            """
            priority = "coalesce(c.n,0),coalesce(ct.last_claim,0),coalesce(p.n,0),coalesce(pt.last_claim,0),"
        row = db.execute(
            f"""SELECT q.run_id::text,q.thread_id::text,q.assistant_id,q.input,
                       q.queue_channel,coalesce(q.queue_scope,q.assistant_id) AS queue_scope
               FROM langgraph.oss_runs AS q {joins} WHERE q.status='queued'
                 AND (%s::text[] IS NULL OR q.assistant_id=ANY(%s::text[]))
                 AND (NOT %s OR q.assistant_id='agent' OR EXISTS (
                     SELECT 1 FROM langgraph.legacy_assistants a
                     WHERE a.assistant_id::text=q.assistant_id AND a.graph_id='agent'))
                 AND NOT EXISTS (
                     SELECT 1 FROM langgraph.oss_runs AS earlier
                     WHERE earlier.thread_id=q.thread_id
                       AND (earlier.status='running' OR
                            (earlier.status='queued' AND
                             (COALESCE(earlier.admission_seq,0),earlier.created_at,earlier.run_id)
                              < (COALESCE(q.admission_seq,0),q.created_at,q.run_id)))
                 )
               ORDER BY {priority} COALESCE(q.admission_seq,0),q.created_at,q.run_id
               FOR UPDATE OF q SKIP LOCKED LIMIT 1""",
            (assistant_ids, assistant_ids, replica_storage.worker_only()),
        ).fetchone()
        if row:
            if fair:
                db.execute(
                    """INSERT INTO langgraph.oss_queue_turns AS t(channel,scope,last_claim)
                              SELECT %s,s,nextval('langgraph.oss_claim_seq')
                              FROM unnest(ARRAY['',%s]::text[]) s
                              ON CONFLICT(channel,scope) DO UPDATE SET last_claim=excluded.last_claim""",
                    (row["queue_channel"], row["queue_scope"]),
                )
            # The checkpoint connection owns execution until finalization or process loss.
            db.execute(
                "SELECT pg_advisory_lock(hashtextextended(%s, 2))", (row["run_id"],)
            )
            db.execute(
                """UPDATE langgraph.oss_runs
                   SET status='running',started_at=clock_timestamp(),executor_service=%s,lease_expires_at=now() + %s * interval '1 second',
                       updated_at=now()
                   WHERE run_id=%s""",
                (
                    os.getenv("RAILWAY_SERVICE_ID", "local"),
                    _RUN_LEASE_SECONDS,
                    row["run_id"],
                ),
            )
        return row


def _lease_heartbeat(stop, run_id):
    while not stop.wait(5):
        try:
            with _db() as db:
                renewed = db.execute(
                    """UPDATE langgraph.oss_runs
                       SET lease_expires_at=now() + %s * interval '1 second'
                       WHERE run_id=%s AND status='running'
                       RETURNING 1""",
                    (_RUN_LEASE_SECONDS, run_id),
                ).fetchone()
            if not renewed:
                return
        except psycopg.Error:
            pass  # A transient database error can recover before the lease expires.


def _publish(client, run_id, kind, value=None):
    try:
        client.publish(
            _run_channel(run_id),
            json.dumps({"kind": kind, "value": value}, default=_json),
        )
    except redis.RedisError:
        pass  # Final state remains queryable in PostgreSQL.


def _assistant_text_event(value):
    message, _metadata = value
    if message.type not in {"ai", "AIMessageChunk"}:
        return None
    content = message.content
    if isinstance(content, list):
        content = "".join(
            part["text"]
            for part in content
            if isinstance(part, dict)
            and part.get("type") == "text"
            and isinstance(part.get("text"), str)
        )
    return (
        [{"type": "ai", "content": content}, {}]
        if isinstance(content, str) and content
        else None
    )


def _execute_queued_run(row, client, db):
    run_id = row["run_id"]
    result = None
    stored_result = None
    status = "succeeded"
    heartbeat_stop = threading.Event()
    heartbeat = threading.Thread(
        target=_lease_heartbeat, args=(heartbeat_stop, run_id), daemon=True
    )
    heartbeat.start()
    try:
        if _run_row(run_id)["cancel_requested"]:
            status = "cancelled"
        else:
            with closing(
                _run(
                    row["assistant_id"],
                    row["input"],
                    row["thread_id"],
                    stream=True,
                    connection=db,
                )
            ) as execution:
                for kind, value in execution:
                    if kind == "messages":
                        if text_event := _assistant_text_event(value):
                            _publish(client, run_id, "messages", text_event)
                        continue
                    result = value
                    _publish(client, run_id, "values", result)
                    # The graph may still be writing checkpoints on its own connection.
                    current = _run_row(run_id)
                    if current["cancel_requested"] or current["status"] != "running":
                        status = (
                            "cancelled" if current["cancel_requested"] else "failed"
                        )
                        break
            if status == "succeeded":
                stored_result = json.loads(json.dumps(result, default=_json))
    except Exception:  # noqa: BLE001 - provider and conversation data stay out of logs
        status = "failed"
    finally:
        heartbeat_stop.set()
        heartbeat.join(timeout=2)
        with db.transaction():
            final = db.execute(
                "SELECT status,cancel_requested FROM langgraph.oss_runs WHERE run_id=%s FOR UPDATE",
                (run_id,),
            ).fetchone()
            if final["status"] == "running":
                if final["cancel_requested"] and status == "succeeded":
                    status = "cancelled"
                db.execute(
                    """UPDATE langgraph.oss_runs
                       SET status=%s,result=%s,lease_expires_at=NULL,updated_at=now()
                       WHERE run_id=%s""",
                    (
                        status,
                        Jsonb(stored_result) if status == "succeeded" else None,
                        run_id,
                    ),
                )
            else:
                status = final["status"]
    _publish(client, run_id, status)


def _worker_loop(stop, client, assistant_ids=None):
    try:
        while not stop.is_set():
            try:
                client.brpop(f"{_RUN_KEY}:wake", timeout=1)
            except redis.RedisError:
                stop.wait(1)
            if replica_storage.worker_only():
                try:
                    replica_storage.check_origin()
                except (OSError, ValueError):
                    stop.wait(1)
                    continue
            try:
                for expired in _expire_runs():
                    _publish(client, expired["run_id"], "failed")
                with _dedicated_db() as db:
                    sweep_at = time.monotonic() + 5
                    while not stop.is_set() and (row := _claim_run(db, assistant_ids)):
                        try:
                            _execute_queued_run(row, client, db)
                        finally:
                            db.execute(
                                "SELECT pg_advisory_unlock(hashtextextended(%s, 2))",
                                (row["run_id"],),
                            )
                        if time.monotonic() >= sweep_at:
                            break
            except psycopg.Error:
                stop.wait(1)
    finally:
        client.close()


def _cancel_run(run_id, client):
    with _db() as db:
        row = db.execute(
            """UPDATE langgraph.oss_runs SET cancel_requested=true,
                      status=CASE WHEN status='queued' THEN 'cancelled' ELSE status END,
                      updated_at=now()
               WHERE run_id=%s AND status IN ('queued','running')
               RETURNING status""",
            (run_id,),
        ).fetchone()
    if row:
        _publish(client, run_id, "cancel_requested")
    return row


async def run_wait(request):
    body = await request.json()
    thread_id = request.path_params.get("thread_id")

    key = request.headers.get("idempotency-key")
    if key is not None:
        if not (_redis_enabled() and thread_id):
            return _response({"detail": "idempotency_not_supported"}, 400)
        try:
            key = str(UUID(key))
            thread_id = str(UUID(thread_id))
        except ValueError:
            return _response({"detail": "invalid_idempotency_key_or_thread"}, 400)

    if _redis_enabled():
        if not body.get("assistant_id") or not isinstance(body.get("input"), dict):
            return _response({"detail": "invalid_request"}, 400)

        # Client keys live in a UUIDv5 namespace, separate from server-generated v4 runs.
        run_id = str(
            uuid5(NAMESPACE_URL, f"urn:zerai:thread-wait:{key}") if key else uuid4()
        )
        try:
            with _redis() as client:
                await run_in_threadpool(
                    _enqueue_run,
                    run_id,
                    body["assistant_id"],
                    body["input"],
                    thread_id,
                    client,
                    key is not None,
                )
        except IdempotencyConflict:
            return _response({"detail": "idempotency_conflict"}, 409)
        deadline = time.monotonic() + 180
        while time.monotonic() < deadline:
            row = await run_in_threadpool(_run_row, run_id)
            if row["status"] in {"succeeded", "failed", "cancelled"}:
                break
            await asyncio.sleep(0.25)
        else:
            row = None
        if row is None:
            return _response({"detail": "run_timeout", "run_id": run_id}, 504)
        if row["status"] != "succeeded":
            return _response({"detail": "run_" + row["status"], "run_id": run_id}, 409)
        return _response(row["result"])

    def invoke():
        with closing(
            _run(body["assistant_id"], body.get("input") or {}, thread_id)
        ) as run:
            return next(run)

    try:
        result = await run_in_threadpool(invoke)
    except KeyError:
        return _response({"detail": "invalid_request"}, 400)
    except ValueError as exc:
        reason = str(exc)
        known = {
            "assistant_not_found",
            "thread_not_found",
            "archived_error_thread",
            "assistant_mismatch",
            "graph_mismatch",
            "thread_busy",
        }
        return _response(
            {"detail": reason if reason in known else "run_failed"},
            409 if reason in known else 500,
        )
    return _response(result)


async def run_stream(request):
    body = await request.json()
    thread_id = request.path_params.get("thread_id")
    if not body.get("assistant_id") or not isinstance(body.get("input"), dict):
        return _response({"detail": "invalid_request"}, 400)
    modes = body.get("stream_mode") or ["values"]
    wants_messages = any(
        mode in {"messages", "messages-tuple"}
        for mode in (modes if isinstance(modes, list) else [modes])
        if isinstance(mode, str)
    )

    if _redis_enabled():
        return await _stream_queued_run(str(uuid4()), wants_messages, body, thread_id)

    def events():
        try:
            for kind, value in _run(
                body["assistant_id"], body["input"], thread_id, stream=True
            ):
                if kind == "messages":
                    value = _assistant_text_event(value) if wants_messages else None
                    if not value:
                        continue
                yield (
                    "event: "
                    + kind
                    + "\ndata: "
                    + json.dumps(
                        _with_delivery_segments(
                            json.loads(json.dumps(value, default=_json))
                        )
                    )
                    + "\n\n"
                )
        except Exception:  # noqa: BLE001 - never leak conversation or provider details
            yield 'event: error\ndata: {"error":"run_failed"}\n\n'

    return StreamingResponse(events(), media_type="text/event-stream")


async def resume_run_stream(request):
    if not _redis_enabled():
        return _response({"detail": "not_available"}, 404)
    try:
        run_id = str(UUID(request.path_params["run_id"]))
    except ValueError:
        return _response({"detail": "invalid_run_id"}, 400)
    if not await run_in_threadpool(_run_row, run_id):
        return _response({"detail": "not_found"}, 404)
    return await _stream_queued_run(run_id, True)


async def _stream_queued_run(run_id, wants_messages, body=None, thread_id=None):
    # Subscribe before submitting. A reconnect observes future fragments and the persisted final snapshot.
    cancel_on_disconnect = body is not None and body.get("on_disconnect") == "cancel"
    subscriber = async_redis.Redis.from_url(
        _redis_url(), decode_responses=True, socket_connect_timeout=2, socket_timeout=2
    )
    pubsub = subscriber.pubsub()
    try:
        await pubsub.subscribe(_run_channel(run_id))
        await pubsub.get_message(ignore_subscribe_messages=True, timeout=1)
        if body is not None:
            with _redis() as client:
                await run_in_threadpool(
                    _enqueue_run,
                    run_id,
                    body["assistant_id"],
                    body["input"],
                    thread_id,
                    client,
                )
    except Exception:
        await pubsub.aclose()
        await subscriber.aclose()
        return _response({"detail": "run_unavailable"}, 503)

    finished = False

    async def events_from_redis():
        nonlocal finished
        last_value = None
        last_check = 0.0
        pubsub_healthy = True
        deadline = time.monotonic() + 300
        while time.monotonic() < deadline:
            message = None
            if pubsub_healthy:
                try:
                    message = await pubsub.get_message(
                        ignore_subscribe_messages=True,
                        timeout=0.5,
                    )
                except redis.RedisError:
                    pubsub_healthy = False
            now = time.monotonic()
            terminal = message and json.loads(message["data"])["kind"] in {
                "succeeded",
                "failed",
                "cancelled",
            }
            if terminal or now - last_check >= 1:
                row = await run_in_threadpool(_run_row, run_id)
                last_check = now
            else:
                row = {"status": "running"}
            messages = [message] if message else []
            if row["status"] in {"succeeded", "failed", "cancelled"} and pubsub_healthy:
                while extra := await pubsub.get_message(
                    ignore_subscribe_messages=True, timeout=0.05
                ):
                    messages.append(extra)
            for item in messages:
                if item["type"] != "message":
                    continue
                event = json.loads(item["data"])
                if event["kind"] == "messages" and wants_messages:
                    yield (
                        "event: messages\ndata: " + json.dumps(event["value"]) + "\n\n"
                    )
                elif event["kind"] == "values":
                    last_value = event["value"]
                    yield (
                        "event: values\ndata: "
                        + json.dumps(_with_delivery_segments(copy.deepcopy(last_value)))
                        + "\n\n"
                    )
            if row["status"] in {"succeeded", "failed", "cancelled"}:
                finished = True
                if row["status"] == "succeeded" and row["result"] != last_value:
                    yield (
                        "event: values\ndata: "
                        + json.dumps(
                            _with_delivery_segments(copy.deepcopy(row["result"]))
                        )
                        + "\n\n"
                    )
                elif row["status"] != "succeeded":
                    yield 'event: error\ndata: {"error":"run_failed"}\n\n'
                return
            if not pubsub_healthy:
                await asyncio.sleep(0.5)
        yield 'event: error\ndata: {"error":"run_timeout"}\n\n'

    async def after_stream():
        try:
            if cancel_on_disconnect and not finished:
                with _redis() as client:
                    await run_in_threadpool(_cancel_run, run_id, client)
        finally:
            await pubsub.aclose()
            await subscriber.aclose()

    return StreamingResponse(
        events_from_redis(),
        media_type="text/event-stream",
        headers={"X-Run-Id": run_id},
        background=BackgroundTask(after_stream),
    )


async def run_status(request):
    try:
        run_id = str(UUID(request.path_params["run_id"]))
    except ValueError:
        return _response({"detail": "invalid_run_id"}, 400)
    row = await run_in_threadpool(_run_row, run_id)
    return _response(row) if row else _response({"detail": "not_found"}, 404)


async def run_cancel(request):
    if not _redis_enabled():
        return _response({"detail": "not_available"}, 404)
    try:
        run_id = str(UUID(request.path_params["run_id"]))
    except ValueError:
        return _response({"detail": "invalid_run_id"}, 400)
    client = _redis()
    try:
        row = await run_in_threadpool(_cancel_run, run_id, client)
    finally:
        client.close()
    return (
        _response({"run_id": run_id, "status": row["status"]})
        if row
        else _response({"detail": "not_found_or_finished"}, 404)
    )


async def replica_resource(request):
    try:
        data = await run_in_threadpool(
            replica_storage.source,
            request.path_params["kind"],
            request.path_params["key"],
        )
    except FileNotFoundError:
        return _response({"detail": "not_found"}, 404)
    except (OSError, ValueError):
        return _response({"detail": "storage_unavailable"}, 503)
    return JSONResponse(data, headers={"Cache-Control": "no-store"})


async def auth(request, call_next):
    if request.url.path == "/info":
        return await call_next(request)
    if replica_storage.worker_only():
        return _response({"detail": "not_found"}, 404)
    if request.url.path.startswith(replica_storage.PREFIX):
        if not replica_storage.valid_token(request.headers.get("x-replica-key", "")):
            return _response({"detail": "unauthorized"}, 401)
    elif not _authorized(request):
        return _response({"detail": "unauthorized"}, 401)
    return await call_next(request)


@asynccontextmanager
async def lifespan(_app):
    global _db_pool
    if replica_storage.worker_only():
        if not _redis_enabled():
            raise RuntimeError("worker_requires_shared_queue")
        await run_in_threadpool(replica_storage.read, "registry", "current")
    _setup()
    stop = threading.Event()
    capacity_monitor = None
    try:
        if _redis_enabled():
            worker_count = int(os.getenv("OSS_RUNTIME_WORKERS", "1"))
            pool_size = int(os.getenv("OSS_RUNTIME_DB_POOL_SIZE", "8"))
            if worker_count < 1 or pool_size < 1:
                raise ValueError("invalid_runtime_capacity")
            _db_pool = ConnectionPool(
                os.environ["SESSION_DATABASE_URL"],
                min_size=0,
                max_size=pool_size,
                kwargs={
                    "autocommit": True,
                    "row_factory": dict_row,
                    "options": "-c search_path=langgraph",
                    "connect_timeout": 5,
                },
                open=True,
            )
            with _redis() as client:
                client.ping()
            assistant_ids = [
                value.strip()
                for value in os.getenv("OSS_RUNTIME_PARALLEL_ASSISTANTS", "").split(",")
                if value.strip()
            ]
            for index in range(worker_count):
                worker = threading.Thread(
                    target=_worker_loop,
                    args=(
                        stop,
                        _redis(),
                        assistant_ids
                        if assistant_ids and (index or replica_storage.worker_only())
                        else None,
                    ),
                    daemon=True,
                    name=f"oss-run-worker-{index}",
                )
                worker.start()
                _run_workers.append(worker)
            if (
                os.getenv("RUNTIME_BURST_URL")
                and os.getenv("OSS_RUNTIME_WORKER_ONLY") != "true"
            ):
                from simple_agent.burst_capacity import watch_queue

                capacity_monitor = threading.Thread(
                    target=watch_queue, args=(stop, _db), daemon=True
                )
                capacity_monitor.start()
        yield
    finally:
        stop.set()
        if capacity_monitor:
            capacity_monitor.join(timeout=5)
        deadline = time.monotonic() + 3
        for worker in _run_workers:
            if os.getenv("OSS_RUNTIME_WORKER_ONLY") == "true":
                worker.join()  # A retiring burst reader finishes its current turn before exiting.
            else:
                worker.join(timeout=max(0, deadline - time.monotonic()))
        _run_workers.clear()
        if _db_pool is not None:
            _db_pool.close()
            _db_pool = None


app = Starlette(
    lifespan=lifespan,
    middleware=[
        Middleware(
            CORSMiddleware,
            allow_origins=[
                origin
                for origin in os.getenv("OSS_RUNTIME_CORS_ORIGINS", "").split(",")
                if origin
            ],
            allow_methods=["GET", "POST", "PATCH", "OPTIONS"],
            allow_headers=["X-Api-Key", "Content-Type"],
            expose_headers=["X-Run-Id"],
        ),
        Middleware(BaseHTTPMiddleware, dispatch=auth),
    ],
    routes=[
        Route("/info", info),
        Route(
            replica_storage.PREFIX + "{kind}/{key}", replica_resource, methods=["GET"]
        ),
        Route(
            "/integrations/elevenlabs/send-demo-email",
            portfolio_voice_email,
            methods=["POST"],
        ),
        Route("/assistants/search", assistant_search, methods=["POST"]),
        Route("/assistants", assistant_create, methods=["POST"]),
        Route("/assistants/{assistant_id}", assistant_get),
        Route("/assistants/{assistant_id}/whatsapp-pilot", pilot_preflight),
        Route("/assistants/{assistant_id}", assistant_update, methods=["PATCH"]),
        Route(
            "/assistants/{assistant_id}/versions", assistant_versions, methods=["POST"]
        ),
        Route(
            "/assistants/{assistant_id}/content-changes",
            assistant_content_changes,
            methods=["GET", "POST"],
        ),
        Route("/threads", thread_create, methods=["POST"]),
        Route("/threads/search", thread_search, methods=["POST"]),
        Route("/threads/{thread_id}", thread_get),
        Route("/threads/{thread_id}", thread_delete, methods=["DELETE"]),
        Route("/threads/{thread_id}/state", thread_state),
        Route("/threads/{thread_id}/history", thread_history, methods=["POST"]),
        Route("/runs/wait", run_wait, methods=["POST"]),
        Route("/threads/{thread_id}/runs/wait", run_wait, methods=["POST"]),
        Route("/threads/{thread_id}/runs/stream", run_stream, methods=["POST"]),
        Route("/runs/{run_id}", run_status),
        Route("/runs/{run_id}/stream", resume_run_stream),
        Route("/runs/{run_id}/cancel", run_cancel, methods=["POST"]),
        Route(
            "/threads/{thread_id}/runs/{run_id}/cancel", run_cancel, methods=["POST"]
        ),
    ],
)
