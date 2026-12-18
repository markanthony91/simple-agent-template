from scripts.benchmark_worker_scale import worker_env, distribution


def test_independent_disks_and_endpoint(tmp_path):
    env = worker_env(tmp_path, "http://127.0.0.1:8001", 2)
    assert env["RAILWAY_SERVICE_ID"] == "worker-2"
    assert env["OSS_RUNTIME_WORKER_ONLY"] == "true"
    assert env["RUNTIME_REPLICA_STORAGE_URL"] == "http://127.0.0.1:8001"
    assert (
        env["OKF_DATA_ROOT"]
        != worker_env(tmp_path, "http://127.0.0.1:8001", 1)["OKF_DATA_ROOT"]
    )


def test_distribution_tracks_handoffs_and_duplicates():
    result = distribution(
        [("a", "owner"), ("a", "worker-1"), ("b", "owner"), ("b", "owner")]
    )
    assert result["executor_turns"] == {"owner": 3, "worker-1": 1}
    assert result["threads_on_multiple_services"] == 1


def test_previous_turn_must_be_present_and_in_order():
    from scripts.benchmark_worker_scale import OrderedModel

    assert OrderedModel.valid_history(["abc-1"], "abc-1")
    assert OrderedModel.valid_history(["abc-1", "abc-2"], "abc-2")
    assert not OrderedModel.valid_history(["abc-2"], "abc-2")
    assert not OrderedModel.valid_history(["abc-1", "abc-3"], "abc-3")
    assert not OrderedModel.valid_history(["def-1", "abc-2"], "abc-2")


def test_worker_loss_rejects_a_shared_turn_or_wrong_topology(tmp_path, monkeypatch):
    import sys

    import pytest

    from scripts import benchmark_worker_scale

    for slots, arrivals in ((8, 36), (12, 72)):
        monkeypatch.setattr(
            sys,
            "argv",
            [
                "scale",
                "--output",
                str(tmp_path / "loss.json"),
                "--drop-worker",
                "--users",
                "36",
                "--arrivals",
                str(arrivals),
                "--slots",
                str(slots),
                "--spread",
                "0.5",
            ],
        )
        with pytest.raises(SystemExit) as error:
            benchmark_worker_scale.main()
        assert error.value.code == 2


def test_worker_loss_waits_for_queue_and_four_active_turns():
    import asyncio
    from types import SimpleNamespace
    from unittest.mock import Mock

    from scripts.benchmark_worker_scale import interrupt_busy_worker

    db, child = Mock(), Mock()
    db.execute.return_value.fetchone.side_effect = [
        (12, 23, 4),
        (12, 24, 3),
        (12, 24, 4),
    ]
    provider = SimpleNamespace(calls={str(i): 1 for i in range(12)})
    stats = asyncio.run(interrupt_busy_worker(db, provider, child, 36))
    assert stats == {"running": 12, "queued": 24, "interrupted": 4}
    assert db.execute.call_count == 3
    child.kill.assert_called_once_with()
    child.wait.assert_called_once_with(timeout=5)
