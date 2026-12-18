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
