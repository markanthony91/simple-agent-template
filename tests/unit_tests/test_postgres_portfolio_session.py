from contextlib import nullcontext
from copy import deepcopy
from types import SimpleNamespace

import pytest

from simple_agent.services import postgres_session_store as module


class FakeDB:
    def __init__(self):
        self.row = None

    def transaction(self):
        return nullcontext()

    def execute(self, sql, args):
        if sql.startswith("SELECT state FROM runtime.sessions"):
            return Result((self.row["state"],) if self.row else None)
        if sql.startswith("INSERT INTO runtime.sessions"):
            if self.row:
                return Result(None)
            if len(args) == 2:
                self.row = {"state": args[1].obj}
                return Result((args[0],))
            self.row = {
                "tenant_id": args[1],
                "portfolio_id": args[2],
                "customer_id": args[3],
                "debt_id": args[4],
                "state": args[5].obj,
            }
            return Result((args[0],))
        if sql.startswith("UPDATE runtime.sessions"):
            self.row = {
                "tenant_id": args[0],
                "portfolio_id": args[1],
                "customer_id": args[2],
                "debt_id": args[3],
                "state": args[4].obj,
            }
            return Result(None)
        raise AssertionError(sql)


class Result:
    def __init__(self, row):
        self.row = row

    def fetchone(self):
        return self.row


def test_existing_postgres_portfolio_session_ignores_legacy_eligibility():
    old = {
        "portfolio_scope_id": 2,
        "fixture": {
            "customer_id": "test-customer",
            "debt": {"current_amount": "850.00"},
            "identity_policy": {"cpf_mode": "first3"},
            "eligibility": {"can_negotiate": False, "max_installments": 1},
        },
    }
    scoped = module.PostgresSessionStore._state(old)
    assert "eligibility" not in scoped["fixture"]
    assert scoped["fixture"]["debt"]["current_amount"] == "850.00"
    assert scoped["fixture"]["identity_policy"] == {"cpf_mode": "first3"}
    assert "eligibility" in old["fixture"]
    legacy = module.PostgresSessionStore._state({"fixture": old["fixture"]})
    assert "eligibility" in legacy["fixture"]
    legacy_scope = module.PostgresSessionStore._state({**old, "portfolio_scope_id": 1})
    assert "eligibility" in legacy_scope["fixture"]


def test_whatsapp_session_keeps_scope_and_rejects_cross_portfolio(monkeypatch):
    db = FakeDB()

    class Pool:
        def connection(self):
            return nullcontext(db)

    monkeypatch.setenv("SESSION_DATABASE_URL", "postgresql://synthetic")
    monkeypatch.setattr(module, "_pool", lambda _dsn: Pool())
    monkeypatch.setattr(
        module.PersistentOKFStore, "active_bundle_id", lambda _self: "snapshot"
    )
    store = module.PostgresSessionStore()
    assert store.ensure_unbound("thread-1", 1, "will-tenant") is True
    assert store.ensure_unbound("thread-1", 1, "will-tenant") is False
    with pytest.raises(ValueError, match="portfolio_scope_mismatch"):
        store.ensure_unbound("thread-1", 2, "usedigi-tenant")


def test_postgres_portfolio_session_is_scoped_and_never_uses_global_fixture(
    monkeypatch,
):
    db = FakeDB()

    class Pool:
        def connection(self):
            return nullcontext(db)

    class Simulator:
        def __init__(self, exists=False):
            self.present = exists

        def exists(self):
            return self.present

        def load(self):
            return {
                "customer_id": "customer-2",
                "identity_validated": True,
                "debt": {"debt_id": "debt-2"},
            }

    simulator = Simulator()
    monkeypatch.setenv("SESSION_DATABASE_URL", "postgresql://synthetic")
    monkeypatch.setattr(module, "_pool", lambda _dsn: Pool())
    monkeypatch.setattr(
        module.PersistentOKFStore, "active_bundle_id", lambda _self: "snapshot"
    )
    monkeypatch.setattr(
        module.SimulatorStore, "for_portfolio", lambda _scope: simulator
    )
    store = module.PostgresSessionStore()

    assert store.ensure_portfolio("thread-1", 2, " tenant-2 ") is True
    assert db.row["state"]["unbound_session"] is True
    assert "fixture" not in db.row["state"]
    assert db.row["portfolio_id"] == "2"
    assert store.ensure_portfolio("thread-1", 2, "tenant-2") is False
    assert store.ensure_unbound("thread-1", 2, "tenant-2") is False
    with pytest.raises(ValueError, match="portfolio_scope_mismatch"):
        store.ensure_unbound("thread-1", 3, "tenant-2")
    with pytest.raises(ValueError, match="portfolio_scope_mismatch"):
        store.ensure_unbound("thread-1", 2, "other-tenant")

    original = db.row
    db.row = None
    with pytest.raises(ValueError, match="demo_simulator_fixture_unavailable"):
        store.ensure_portfolio(
            "thread-public", 2, "tenant-2", demo_profile={"full_name": "Mariane"}
        )

    db.row = None
    assert (
        store.ensure_portfolio(
            "thread-2", 2, "tenant-2", snapshot_id="portfolio-release"
        )
        is True
    )
    assert db.row["state"]["snapshot_id"] == "portfolio-release"
    db.row = None
    assert store.ensure_portfolio("thread-3", 2, "tenant-2", snapshot_id=None) is True
    assert db.row["state"]["snapshot_id"] is None
    db.row = original
    with pytest.raises(ValueError, match="portfolio_scope_mismatch"):
        store.ensure_portfolio("thread-1", 3, "tenant-2")

    simulator.present = True
    monkeypatch.setattr(
        simulator,
        "load",
        lambda: {
            "customer_id": "customer-2",
            "full_name": "Rogério",
            "cpf": "52998224725",
            "birth_date": "1990-01-01",
            "institution": "Usedigi",
            "product": "Consignado",
            "debt": {
                "debt_id": "debt-2",
                "current_amount": "850.00",
                "principal_balance": "400.00",
                "due_date": "2026-08-17",
            },
        },
    )
    db.row = None
    assert store.ensure_portfolio(
        "thread-public",
        2,
        "tenant-2",
        demo_profile={
            "full_name": "Mariane",
            "current_amount": "456.00",
            "days_overdue": 60,
            "cpf": "52998224725",
            "phone": "+5511999999999",
        },
        name_provided=True,
    )
    assert db.row["state"]["fixture"]["full_name"] == "Mariane"
    assert db.row["state"]["fixture"]["cpf"] == "52998224725"
    assert db.row["state"]["fixture"]["phone"] == "+5511999999999"
    assert db.row["state"]["fixture"]["debt"]["current_amount"] == "456.00"
    assert db.row["state"]["fixture"]["debt"]["original_amount"] == "456.00"
    assert "principal_balance" not in db.row["state"]["fixture"]["debt"]
    assert db.row["state"]["fixture"]["debt"]["days_overdue"] == 60
    assert db.row["state"]["portfolio_scope_id"] == 2
    assert db.row["state"]["name_context"] == {"provided": True, "source": "form"}
    assert db.row["state"]["identity_verified"] is False
    db.row = None
    assert store.ensure_portfolio(
        "thread-fallback",
        2,
        "tenant-2",
        demo_profile={
            "full_name": "Mariane",
            "current_amount": "456.00",
            "days_overdue": 60,
        },
    )
    assert "name_context" not in db.row["state"]
    assert store.ensure_portfolio("thread-public", 2, "tenant-2") is False
    db.row = original
    db.row["state"] = {"fixture": {"customer_id": "global"}, "identity_verified": True}
    assert store.ensure_portfolio("thread-1", 2, "tenant-2") is True
    assert db.row["state"]["fixture"]["customer_id"] == "customer-2"
    assert db.row["state"]["fixture"]["debt"]["principal_balance"] == "400.00"
    assert "identity_validated" not in db.row["state"]["fixture"]
    assert db.row["state"]["identity_verified"] is False
    assert (db.row["customer_id"], db.row["debt_id"]) == ("customer-2", "debt-2")

    db.row["state"] = {"demo_session": True}
    assert store.ensure_portfolio("thread-1", 2, "tenant-2") is False
    assert db.row["state"] == {"demo_session": True}


@pytest.mark.parametrize(
    "scope,authenticated,amount,expected",
    [
        (5, True, "1200.00", True),
        (5, False, "1200.00", False),
        (5, True, "1300.00", False),
        (2, True, "1200.00", False),
    ],
)
def test_only_the_authenticated_fastcollect_demo_keeps_a_matching_principal(
    monkeypatch, scope, authenticated, amount, expected
):
    from simple_agent.services.simulator_store import DEFAULT_FIXTURE

    db = FakeDB()
    original_debt = DEFAULT_FIXTURE["debt"].copy()
    simulator = SimpleNamespace(
        exists=lambda: True,
        load=lambda: {
            **deepcopy(DEFAULT_FIXTURE),
            "fastcollect_demo_principal_balance": "1200.00",
        },
    )
    monkeypatch.setenv("SESSION_DATABASE_URL", "postgresql://synthetic")
    monkeypatch.setattr(
        module,
        "_pool",
        lambda _dsn: SimpleNamespace(connection=lambda: nullcontext(db)),
    )
    monkeypatch.setattr(
        module.SimulatorStore, "for_portfolio", lambda _scope: simulator
    )
    store = module.PostgresSessionStore()
    assert store.ensure_portfolio(
        "test-principal",
        scope,
        "tenant",
        snapshot_id="synthetic",
        demo_profile={
            "full_name": "Cliente teste",
            "cpf": "12345678901",
            "current_amount": amount,
            "days_overdue": 60,
        },
        name_provided=True,
        authenticated_fastcollect_demo=authenticated,
    )
    state = db.row["state"]
    assert state.get("fastcollect_principal_demo", False) is expected
    principal = state["fixture"]["debt"].get("principal_balance")
    assert principal == ("1200.00" if expected else None)
    assert "fastcollect_demo_principal_balance" not in state["fixture"]
    assert DEFAULT_FIXTURE["debt"] == original_debt


@pytest.mark.parametrize("name_provided,display", [(True, "Lia"), (False, "CLIENTE")])
def test_authenticated_workflow_demo_creates_a_session_without_debt(
    monkeypatch,
    name_provided,
    display,
):
    db = FakeDB()
    monkeypatch.setenv("SESSION_DATABASE_URL", "postgresql://synthetic")
    monkeypatch.setattr(
        module, "_pool", lambda _: SimpleNamespace(connection=lambda: nullcontext(db))
    )
    monkeypatch.setattr(
        module.PersistentOKFStore,
        "active_bundle_id",
        lambda _: pytest.fail("Demonstração não deve precisar de um snapshot"),
    )
    monkeypatch.setattr(
        module.SimulatorStore,
        "for_portfolio",
        lambda _: pytest.fail("Demonstração não deve carregar dívida"),
    )
    store = module.PostgresSessionStore()
    values = dict(
        demo_profile={"full_name": "Lia de Teste"},
        name_provided=name_provided,
        authenticated_fastcollect_demo=True,
        demo_cpf_step=True,
    )
    assert store.ensure_portfolio("chat-demo", 5, "tenant-demo", **values)
    state = db.row["state"]
    assert state["unbound_session"]
    assert state["fastcollect_demo_cpf_step"] == "not_requested"
    assert state["fastcollect_demo_display_name"] == display
    assert state["snapshot_id"] is None and "fixture" not in state
    assert db.row["debt_id"] is None and db.row["customer_id"] is None
    assert state["identity_verified"] is False and state["payments"] == {}
    state["fastcollect_demo_cpf_step"] = "completed"
    assert not store.ensure_portfolio("chat-demo", 5, "tenant-demo", **values)
    assert db.row["state"]["fastcollect_demo_cpf_step"] == "completed"


def test_concurrent_first_sessions_share_one_connection_pool(monkeypatch):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier
    from time import sleep

    gate = Barrier(8)
    opened = []

    def connect(*args, **kwargs):
        sleep(0.02)
        pool = object()
        opened.append(pool)
        return pool

    def open_session(_):
        gate.wait(timeout=5)
        return module.PostgresSessionStore().pool

    monkeypatch.setenv("SESSION_DATABASE_URL", "postgresql://synthetic-pool-race")
    monkeypatch.setattr(module, "ConnectionPool", connect)
    with ThreadPoolExecutor(max_workers=8) as workers:
        pools = list(workers.map(open_session, range(8)))
    assert len(opened) == 1
    assert all(pool is opened[0] for pool in pools)
