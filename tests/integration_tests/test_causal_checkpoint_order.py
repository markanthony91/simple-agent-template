"""Opt-in PostgreSQL regression with real graph checkpoints and two connections."""

import os
from operator import add
from typing import Annotated, TypedDict
from uuid import uuid4

import psycopg
import pytest
from langgraph.checkpoint.postgres import PostgresSaver
from langgraph.graph import END, START, StateGraph
from psycopg.types.json import Jsonb

from simple_agent.checkpoint_order import OrderedPostgresSaver, _legacy_order_changes


class Count(TypedDict):
    count: Annotated[int, add]


def _rename_checkpoint(db, thread, old, new):
    with db.transaction():
        db.execute(
            """update checkpoints set checkpoint_id=%s, checkpoint=jsonb_set(checkpoint,'{id}',%s)
               where thread_id=%s and checkpoint_id=%s""",
            (new, Jsonb(new), thread, old),
        )
        db.execute(
            "update checkpoints set parent_checkpoint_id=%s where thread_id=%s and parent_checkpoint_id=%s",
            (new, thread, old),
        )
        db.execute(
            "update checkpoint_writes set checkpoint_id=%s where thread_id=%s and checkpoint_id=%s",
            (new, thread, old),
        )


def test_legacy_order_preserves_forks():
    # A new clock made the parent "z" look later than both of its children.
    parents = {"z": None, "a": "z", "b": "z", "c": "a"}
    changes = {cid: key for key, cid in _legacy_order_changes(parents)}
    order = sorted(parents, key=lambda cid: changes.get(cid, cid))
    assert order == ["z", "a", "b", "c"]
    assert _legacy_order_changes({"a": None, "c": "a", "b": "a"}) == []
    with pytest.raises(ValueError, match="checkpoint_parent_cycle"):
        _legacy_order_changes({"a": "b", "b": "a"})


def test_checkpoint_continuation_after_clock_reversal():
    dsn = os.getenv("OSS_CHECKPOINT_ORDER_TEST_DATABASE_URL")
    if not dsn:
        pytest.skip(
            "set OSS_CHECKPOINT_ORDER_TEST_DATABASE_URL to a disposable empty DB"
        )
    builder = StateGraph(Count)
    builder.add_node("increment", lambda _: {"count": 1})
    builder.add_edge(START, "increment")
    builder.add_edge("increment", END)
    thread = str(uuid4())
    config = {"configurable": {"thread_id": thread}}

    def connect():
        return psycopg.connect(dsn, autocommit=True, options="-c search_path=langgraph")

    with connect() as first, connect() as second:
        assert (
            first.execute("select to_regnamespace('langgraph')").fetchone()[0] is None
        )
        first.execute("create schema langgraph")
        legacy = PostgresSaver(first)
        legacy.setup()
        original = builder.compile(checkpointer=legacy)
        assert original.invoke({"count": 1}, config)["count"] == 2
        old_leaf = original.get_state(config)
        leaf_id = old_leaf.config["configurable"]["checkpoint_id"]
        parent_id = old_leaf.parent_config["configurable"]["checkpoint_id"]
        # Emulate an earlier replica's advanced clock, without changing production ID generation.
        future = "ffffffff-ffff-6fff-bfff-ffffffffffff"
        _rename_checkpoint(first, thread, parent_id, future)
        assert (
            original.get_state(config).config["configurable"]["checkpoint_id"] == future
        )
        first.execute(
            "update checkpoints set checkpoint=jsonb_set(checkpoint,'{v}','3') where checkpoint_id=%s",
            (leaf_id,),
        )
        # Rehearse a previously interrupted concurrent index build as well.
        with pytest.raises(psycopg.errors.UniqueViolation):
            first.execute(
                "create unique index concurrently checkpoints_causal_read_idx on checkpoints(thread_id)"
            )
        saved = first.execute(
            "select checkpoint_id,parent_checkpoint_id,checkpoint,metadata from checkpoints order by checkpoint_id"
        ).fetchall()
        primary = OrderedPostgresSaver(first)
        primary.setup()
        assert (
            first.execute(
                "select checkpoint_id,parent_checkpoint_id,checkpoint,metadata from checkpoints order by checkpoint_id"
            ).fetchall()
            == saved
        )
        fixed = builder.compile(checkpointer=primary)
        assert fixed.get_state(config).values == {"count": 2}
        assert [
            s.config["configurable"]["checkpoint_id"]
            for s in fixed.get_state_history(config, limit=2)
        ] == [leaf_id, future]
        assert (
            next(
                fixed.get_state_history(config, before=old_leaf.config, limit=1)
            ).config["configurable"]["checkpoint_id"]
            == future
        )
        with first.transaction():
            first.execute("lock table checkpoints in row exclusive mode")
            second.execute("set statement_timeout='1500ms'")
            OrderedPostgresSaver(second).setup()
        replica = builder.compile(checkpointer=OrderedPostgresSaver(second))
        assert replica.invoke({"count": 2}, config)["count"] == 5
        # Reverse a pair written after migration as well.
        previous = replica.get_state(config)
        low = "00000000-0000-6000-8000-000000000001"
        _rename_checkpoint(
            second, thread, previous.config["configurable"]["checkpoint_id"], low
        )
        v5 = replica.get_state(config)
        assert v5.config["configurable"]["checkpoint_id"] == low
        assert fixed.get_state(config).values == {"count": 5}
        # Explicit fork and rollback queries retain independent histories.
        assert fixed.invoke({"count": 10}, old_leaf.config)["count"] == 13
        assert replica.get_state(config).values == {"count": 13}
        assert replica.get_state(v5.config).values == {"count": 5}
        assert replica.get_state(old_leaf.config).values == {"count": 2}
        # Replaying the same persisted write keeps its original position.
        prior = primary.get_tuple(v5.config)
        primary.put(prior.parent_config, prior.checkpoint, prior.metadata, {})
        assert replica.get_state(config).values == {"count": 13}
        latest = replica.get_state(config)
        prev = next(replica.get_state_history(config, before=latest.config, limit=1))
        assert (
            prev.config["configurable"]["checkpoint_id"]
            == latest.parent_config["configurable"]["checkpoint_id"]
        )
        assert (
            next(
                replica.get_state_history(
                    config, filter={"step": v5.metadata["step"]}, limit=1
                )
            ).metadata["step"]
            == v5.metadata["step"]
        )
        assert sum(1 for _ in primary.list(None, before=latest.config, limit=1)) == 1

        before_id = {
            "configurable": {
                "checkpoint_id": latest.config["configurable"]["checkpoint_id"]
            }
        }
        assert next(primary.list(None, before=before_id, limit=1)).config == prev.config
