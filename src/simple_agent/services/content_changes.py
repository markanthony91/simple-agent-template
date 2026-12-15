"""Private scope-2 edits. Store receipts, never a second copy of chat text."""

import hashlib
import json
import os
import re

from simple_agent.services import quote_edits as edits
from simple_agent.services.workflow_phrases import apply_phrase


class Refused(ValueError):
    def __init__(self, code, status=400):
        super().__init__(code)
        self.status = status


def enabled():
    return os.getenv("CONTENT_CHANGES_ENABLED") == "true"


def setup(db):
    if enabled():
        db.execute("""CREATE TABLE IF NOT EXISTS langgraph.oss_content_receipts (
            assistant_id uuid NOT NULL,
            request_key text NOT NULL,
            fingerprint text NOT NULL,
            version integer NOT NULL,
            changed boolean NOT NULL,
            created_at timestamptz NOT NULL DEFAULT now(),
            hostname text NOT NULL,
            PRIMARY KEY (assistant_id,request_key)
        )""")


def validate(body, seal):
    required = {
        "category",
        "scope_id",
        "tenant_id",
        "thread_id",
        "session_id",
        "version",
        "request_key",
        "request_hash",
        "original",
        "rewritten",
    }
    if not isinstance(body, dict) or not required <= body.keys() <= required | {
        "instruction",
        "message_id",
    }:
        raise Refused("invalid_request")
    if (
        len(seal) > 2048
        or not re.fullmatch(
            r"[A-Za-z0-9+/]{16}\.[A-Za-z0-9+/]{22}==\.[A-Za-z0-9+/]+={0,2}", seal
        )
        or body["category"] != "Frase"
        or type(body["version"]) is not int
        or not 0 < body["version"] < 2147483647
        or type(body["scope_id"]) is not int
        or body["scope_id"] != 2
        or not all(edits.valid_uuid(body[k]) for k in ("tenant_id", "thread_id"))
        or not all(
            isinstance(body[k], str) and re.fullmatch("[a-f0-9]{64}", body[k])
            for k in ("request_key", "request_hash")
        )
        or not isinstance(body["session_id"], str)
        or not re.fullmatch("[a-f0-9]{32}", body["session_id"])
    ):
        raise Refused("invalid_request")
    for field in ("original", "rewritten", "instruction", "message_id"):
        text = body.get(field, "")
        if (
            not isinstance(text, str)
            or len(text) > 4000
            or (field in body and field != "instruction" and not text.strip())
            or any(not (c.isprintable() or c == "\n") for c in text)
        ):
            raise Refused("invalid_request")


def identity(record, assistant_id):
    meta = record.get("metadata") or {}
    context = record.get("context") or {}
    if not isinstance(meta, dict) or not isinstance(context, dict):
        raise Refused("invalid_session", 403)
    scope = context.get("portfolio_context") or {}
    tenant = meta.get("zerai_tenant_id")
    if not (
        isinstance(scope, dict)
        and record.get("assistant_id") == assistant_id
        and record.get("graph_id") == "agent"
        and meta.get("zerai_scope_id") == str(scope.get("scope_id")) == "2"
        and edits.valid_uuid(tenant)
        and scope.get("tenant_id") == tenant
    ):
        raise Refused("invalid_session", 403)
    return {"assistant_id": assistant_id, "tenant_id": tenant, "scope_id": 2}


def _edited_workflow(db, data, record, state):
    thread = db.execute(
        """SELECT t.thread_id::text, t.metadata,
                  split_part(trim(s.state #>> '{fixture,full_name}'), ' ', 1) AS first_name,
                  s.state #>> '{fixture,creditor_name}' AS creditor,
                  s.state #>> '{fixture,debt,due_date}' AS due_date,
                  s.state #>> '{fixture,debt,current_amount}' AS amount,
                  encode(sha256(convert_to(t.instruction_snapshot->>'active_workflow','UTF8')), 'hex') AS workflow_sha256
           FROM langgraph.oss_threads t JOIN runtime.sessions s ON s.id=t.thread_id::text
           WHERE t.thread_id=%s AND t.metadata->>'assistant_id'=%s
             AND t.metadata->>'demo_session_id'=%s AND t.metadata->>'zerai_scope_id'='2'
             AND t.metadata->>'graph_id'='agent' AND t.status <> 'error'
             AND s.tenant_id=%s AND s.portfolio_id='2' FOR SHARE OF t""",
        (
            data["thread_id"],
            record["assistant_id"],
            data["session_id"],
            data["tenant_id"],
        ),
    ).fetchone()
    if not thread or not thread["workflow_sha256"]:
        raise Refused("missing_origin", 422)
    messages = state(db, data["thread_id"])["values"].get("messages", [])
    # Keep turn boundaries without copying unrelated customer or tool content.
    evidence = []
    for msg in messages:
        item = {"type": msg.type, "id": msg.id}
        if msg.type == "tool" and msg.name == "generate_payment_offer":
            item.update(name=msg.name, content=msg.content)
        elif msg.type == "ai":
            content = msg.content
            if isinstance(content, list):
                content = "".join(
                    part["text"]
                    for part in content
                    if isinstance(part, dict)
                    and part.get("type") == "text"
                    and isinstance(part.get("text"), str)
                )
            item.update(
                content=content,
                tool_calls=bool(msg.tool_calls),
                additional_kwargs=msg.additional_kwargs,
            )
        evidence.append(item)
    thread["values"] = {"messages": evidence}
    try:
        fields = edits.portal_phrase(data, thread)
        result = apply_phrase(thread, record, thread_id=data["thread_id"], **fields)
        if len(result.encode()) > 250_000:
            raise Refused("protected_fields", 422)
        return result
    except edits.MissingOrigin:
        raise Refused("missing_origin", 422) from None
    except edits.AmbiguousOrigin:
        raise Refused("ambiguous_origin", 422) from None
    except edits.ProtectedFields:
        raise Refused("protected_fields", 422) from None
    except edits.Clarify:
        raise Refused("unconfirmed_edit", 422) from None


def process(db, assistant_id, data, state, save):
    # Lock the same row as PATCH and restore. Re-read the receipt before testing
    # the current version so a lost reply is recoverable even after later edits.
    row = db.execute(
        "SELECT record FROM langgraph.legacy_assistants WHERE assistant_id=%s"
        + (" FOR UPDATE" if data else ""),
        (assistant_id,),
    ).fetchone()
    if not row:
        raise Refused("invalid_session", 403)
    record = row["record"]
    result = identity(record, assistant_id)
    if data is None:
        return {**result, "status": "ready"}
    if result["tenant_id"] != data["tenant_id"]:
        raise Refused("invalid_session", 403)
    fingerprint = hashlib.sha256(json.dumps(data, sort_keys=True).encode()).hexdigest()
    key = (assistant_id, data["request_key"])
    prior = db.execute(
        "SELECT version,changed,fingerprint FROM langgraph.oss_content_receipts WHERE assistant_id=%s AND request_key=%s",
        key,
    ).fetchone()
    if prior:
        if prior["fingerprint"] != fingerprint:
            raise Refused("idempotency_conflict", 409)
        version, changed = prior["version"], prior["changed"]
    else:
        if record["version"] != data["version"]:
            raise Refused("stale_revision", 409)
        context = record["context"]
        sources = context.get("instruction_sources", {})
        if (
            not isinstance(sources, dict)
            or sources.get("active_workflow", "local") != "local"
        ):
            raise Refused("global_workflow", 409)
        workflow = _edited_workflow(db, data, record, state)
        changed = workflow != context["active_workflow"]
        version = record["version"] + int(changed)
        if changed:
            save(record, {**context, "active_workflow": workflow})
        db.execute(
            """INSERT INTO langgraph.oss_content_receipts
            (assistant_id,request_key,fingerprint,version,changed,hostname)
            VALUES (%s,%s,%s,%s,%s,%s)""",
            (*key, fingerprint, version, changed, os.uname().nodename),
        )
    return {
        **result,
        "status": "active" if changed else "unchanged",
        "version": version,
        "request_hash": data["request_hash"],
        "replayed": prior is not None,
    }
