import threading
from unittest.mock import Mock

import pytest
from starlette.testclient import TestClient

from simple_agent import burst_capacity as burst


def test_standby_accepts_only_authorized_bounded_leases(monkeypatch):
    async def parked(app):
        await burst.asyncio.Future()

    monkeypatch.setattr(burst, "_manage", parked)
    monkeypatch.setenv("OSS_RUNTIME_WORKER_ONLY", "true")
    token = "t" * 32
    monkeypatch.setenv("RUNTIME_BURST_TOKEN", token)
    headers = {"Authorization": "Bearer " + token}
    with TestClient(burst.app) as client:
        assert client.get("/info").json()["phase"] == "standby"
        assert client.post("/capacity/wake").status_code == 401
        for seconds in [True, 0, 3601, None]:
            assert (
                client.post(
                    "/capacity/wake", json={"seconds": seconds}, headers=headers
                ).status_code
                == 400
            )
        assert client.post(
            "/capacity/wake", json={"seconds": 50}, headers=headers
        ).is_success
        until = burst.app.state.until
        assert client.post(
            "/capacity/wake", json={"seconds": 10}, headers=headers
        ).is_success
        assert burst.app.state.until == until


def test_rejects_untrusted_target(monkeypatch):
    monkeypatch.setenv("RUNTIME_BURST_URL", "https://example.org")
    with pytest.raises(ValueError, match="invalid_burst_service_url"):
        burst.wake()


def test_oldest_waiting_turn_wakes_a_single_worker_service(monkeypatch):
    from contextlib import nullcontext

    stop = threading.Event()
    db = Mock()
    db.execute.return_value.fetchone.return_value = {"oldest": 0.36, "busy": 4}
    woke = []

    def wake():
        woke.append(1)
        stop.set()

    monkeypatch.setattr(burst, "wake", wake)
    burst.watch_queue(stop, lambda: nullcontext(db))
    assert woke == [1]
