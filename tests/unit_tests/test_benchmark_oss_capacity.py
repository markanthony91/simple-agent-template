from scripts.benchmark_oss_capacity import schedule_metrics


def test_scheduled_start_detects_generator_delay_and_keeps_failed_turns():
    base = {"scheduled_at": 10, "start_at": 10, "channel": "web", "first": 2}
    stats = schedule_metrics(
        [
            base,
            {**base, "start_at": 12},
            {**base, "channel": "whatsapp", "first": None, "error": "http_409"},
            {**base, "scheduled_at": 310, "start_at": 310},
        ],
        10,
    )
    assert stats["scheduled_arrivals"] == 4
    assert stats["initial_to_last_request_seconds"] == 300
    assert stats["client_schedule_lag_seconds"]["p100"] == 2
    assert stats["five_minute_windows_from_scheduled_arrival"] == {
        0: {
            "web": {"turns": 2, "within_3s": 1},
            "whatsapp": {"turns": 1, "within_3s": 0},
        },
        1: {"web": {"turns": 1, "within_3s": 1}},
    }
