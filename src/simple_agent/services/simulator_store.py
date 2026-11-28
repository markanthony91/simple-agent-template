from __future__ import annotations

import json
import os
import tempfile
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Any
from simple_agent.services import replica_storage
from simple_agent.services.simulator_schema import normalize_fixture


DEFAULT_FIXTURE: dict[str, Any] = {
    "customer_id": "CUS-001",
    "full_name": "João da Silva",
    "cpf": "12345678900",
    "birth_date": "1985-04-17",
    "identity_validated": False,
    "institution": "FastPay",
    "product": "cartao_de_credito",
    "debt": {
        "debt_id": "DEBT-001",
        "contract_id": "CTR-93821",
        "original_amount": "5000.00",
        "current_amount": "5873.42",
        "due_date": "2026-04-10",
        "status": "overdue",
    },
    "eligibility": {
        "can_negotiate": True,
        "max_installments": 10,
        "max_discount_percentage": "20",
    },
}


class SimulatorStore:
    """Persistent fixture used only by the debt-collection simulator tools."""

    def __init__(
        self,
        root: Path | None = None,
        *,
        create_default: bool = True,
        policy_only: bool = False,
    ):
        configured = os.getenv("SIMULATOR_ROOT", "/data/simulator")
        self.root = (root or Path(configured)).resolve()
        self.file = self.root / "customer.json"
        self.policy_only = policy_only
        self.replica_key = "default"
        self.root.mkdir(parents=True, exist_ok=True)
        if (
            create_default
            and not replica_storage.worker_only()
            and not self.file.exists()
        ):
            self.save(DEFAULT_FIXTURE)

    @classmethod
    def for_portfolio(cls, scope_id: int) -> "SimulatorStore":
        if type(scope_id) is not int or scope_id <= 0:
            raise ValueError("invalid_portfolio_scope")
        configured = Path(os.getenv("SIMULATOR_ROOT", "/data/simulator"))
        store = cls(
            configured / "portfolios" / str(scope_id),
            create_default=False,
            policy_only=scope_id > 1,
        )
        store.replica_key = str(scope_id)
        return store

    def exists(self) -> bool:
        if replica_storage.worker_only():
            try:
                self.load()
            except FileNotFoundError:
                return False
            return True
        return self.file.is_file()

    def _normalize(self, fixture: dict[str, Any]) -> dict[str, Any]:
        if self.policy_only:
            fixture = {
                key: value for key, value in fixture.items() if key != "eligibility"
            }
        payload = normalize_fixture(fixture)
        if self.policy_only:
            payload.pop("eligibility", None)
        return payload

    def _write_atomic(self, payload: dict[str, Any]) -> None:
        fd, tmp_name = tempfile.mkstemp(prefix="customer", suffix=".tmp", dir=self.root)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                json.dump(payload, handle, ensure_ascii=False, indent=2)
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(tmp_name, self.file)
        finally:
            if os.path.exists(tmp_name):
                os.unlink(tmp_name)

    def load(self) -> dict[str, Any]:
        if replica_storage.worker_only():
            return self._normalize(replica_storage.read("fixture", self.replica_key))
        try:
            payload = json.loads(self.file.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            raise ValueError("simulator_fixture_unavailable") from exc
        return self._normalize(payload)

    def save(self, fixture: dict[str, Any]) -> dict[str, Any]:
        if replica_storage.worker_only():
            raise PermissionError("read_only_worker")
        if not isinstance(fixture, dict):
            raise ValueError("fixture must be an object")
        payload = self._normalize(fixture)
        payload["updated_at"] = datetime.now(timezone.utc).isoformat()
        self._write_atomic(payload)
        return payload

    def days_overdue(self, due_date: str | None) -> int | None:
        if not due_date:
            return None
        try:
            due = date.fromisoformat(due_date)
        except ValueError:
            return None
        return max(0, (datetime.now(timezone.utc).date() - due).days)
