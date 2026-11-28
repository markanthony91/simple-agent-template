"""Order OSS checkpoints independently of the wall clocks of Runtime replicas."""

from collections import defaultdict
from heapq import heapify, heappop, heappush

from langgraph.checkpoint.base import get_checkpoint_id
from langgraph.checkpoint.postgres import PostgresSaver


# Old checkpoints retain their UUID order except where it contradicts a parent link.
_ORDER = "COALESCE(write_seq,0) DESC, COALESCE(legacy_order_id,checkpoint_id) DESC"


def _legacy_order_changes(parents):
    """Topologically sort using original IDs as tie breakers; preserve forks."""
    children = defaultdict(list)
    ready = []
    for child, parent in parents.items():
        if parent in parents:
            children[parent].append(child)
        else:
            ready.append(child)
    heapify(ready)
    order = []
    while ready:
        checkpoint = heappop(ready)
        order.append(checkpoint)
        for child in children[checkpoint]:
            heappush(ready, child)
    if len(order) != len(parents):
        raise ValueError("checkpoint_parent_cycle")
    return [(key, cid) for key, cid in zip(sorted(parents), order) if key != cid]


class OrderedPostgresSaver(PostgresSaver):
    def setup(self):
        super().setup()
        # The owner holds the service's session-level bootstrap lock on this connection.
        with self._cursor() as cur:
            index = cur.execute(
                """SELECT indisvalid FROM pg_index
                   WHERE indexrelid=to_regclass('langgraph.checkpoints_causal_read_idx')"""
            ).fetchone()
            if index and index["indisvalid"]:
                return
            if index:
                cur.execute(
                    "DROP INDEX CONCURRENTLY langgraph.checkpoints_causal_read_idx"
                )
            # Separate the brief catalog lock from the repair and concurrent index build.
            with self.conn.transaction():
                cur.execute("SET LOCAL lock_timeout='3s'")
                cur.execute(
                    "CREATE SEQUENCE IF NOT EXISTS langgraph.checkpoint_write_seq"
                )
                cur.execute(
                    """ALTER TABLE langgraph.checkpoints
                       ADD COLUMN IF NOT EXISTS write_seq bigint,
                       ADD COLUMN IF NOT EXISTS legacy_order_id text,
                       ALTER COLUMN write_seq SET DEFAULT nextval('langgraph.checkpoint_write_seq')"""
                )
            affected = cur.execute(
                """SELECT DISTINCT thread_id,checkpoint_ns FROM langgraph.checkpoints
                   WHERE write_seq IS NULL AND parent_checkpoint_id > checkpoint_id"""
            ).fetchall()
            for scope in affected:
                ids = (scope["thread_id"], scope["checkpoint_ns"])
                with self.conn.transaction():
                    rows = cur.execute(
                        """SELECT checkpoint_id,parent_checkpoint_id FROM langgraph.checkpoints
                           WHERE thread_id=%s AND checkpoint_ns=%s AND write_seq IS NULL""",
                        ids,
                    ).fetchall()
                    changes = _legacy_order_changes(
                        {
                            row["checkpoint_id"]: row["parent_checkpoint_id"]
                            for row in rows
                        }
                    )
                    cur.executemany(
                        """UPDATE langgraph.checkpoints SET legacy_order_id=%s
                           WHERE checkpoint_id=%s AND thread_id=%s AND checkpoint_ns=%s
                             AND write_seq IS NULL""",
                        [(key, cid, *ids) for key, cid in changes],
                    )
            cur.execute(
                """CREATE INDEX CONCURRENTLY checkpoints_causal_read_idx ON langgraph.checkpoints
                   (thread_id,checkpoint_ns,COALESCE(write_seq,0) DESC,
                    COALESCE(legacy_order_id,checkpoint_id) DESC)"""
            )

    def get_tuple(self, config):
        if get_checkpoint_id(config):
            return super().get_tuple(config)
        configurable = {"checkpoint_ns": "", **config["configurable"]}
        return next(self.list({**config, "configurable": configurable}, limit=1), None)

    def list(self, config, *, filter=None, before=None, limit=None):
        where, params = self._search_where(config, filter, None)
        if before is not None:
            # A cursor can contain just its ID. Inherit its scope from the listing.
            cursor = {
                **(config or {}).get("configurable", {}),
                **before["configurable"],
            }
            if "thread_id" in cursor:
                condition, args = self._search_where(
                    {"configurable": cursor}, None, None
                )
            else:
                condition, args = "WHERE checkpoint_id=%s", [get_checkpoint_id(before)]
            where += (" AND " if where else " WHERE ") + (
                "(COALESCE(write_seq,0),COALESCE(legacy_order_id,checkpoint_id)) < "
                "(SELECT COALESCE(MAX(write_seq),0),COALESCE(MAX(legacy_order_id),%s) "
                "FROM checkpoints " + condition + ")"
            )
            params.extend([get_checkpoint_id(before), *args])
        query = self.SELECT_SQL + where + " ORDER BY " + _ORDER
        if limit is not None:
            query += " LIMIT %s"
            params.append(int(limit))
        with self._cursor() as cur:
            rows = cur.execute(query, params).fetchall()
        for row in rows:
            if row["checkpoint"]["v"] < 4 and row["parent_checkpoint_id"]:
                # Preserve upstream conversion of pending sends from pre-v4 checkpoints.
                exact = {
                    k: row[k] for k in ("thread_id", "checkpoint_ns", "checkpoint_id")
                }
                item = super().get_tuple({"configurable": exact})
                if item:
                    yield item
            else:
                yield self._load_checkpoint_tuple(row)
