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


def test_rejection_is_not_reclassified_as_a_portfolio_mismatch():
    import asyncio
    from collections import Counter
    from types import SimpleNamespace
    from unittest.mock import Mock

    import httpx
    from scripts.benchmark_oss_capacity import stage

    async def reject():
        def handle(request):
            return httpx.Response(200 if request.url.path == "/threads" else 503)

        db = Mock()
        db.execute.return_value.fetchall.return_value = []
        db.execute.return_value.fetchone.return_value = (0,)
        args = SimpleNamespace(
            whatsapp_percent=0, arrivals=1, spread=1, fair_queue=True
        )
        async with httpx.AsyncClient(transport=httpx.MockTransport(handle)) as client:
            return await stage(
                client,
                ["http://localhost"],
                ["test"],
                db,
                1,
                args,
                SimpleNamespace(calls=Counter()),
                {},
            )

    assert asyncio.run(reject())["errors"] == {"http_503": 1}


def test_scheduled_at_five_minute_boundary_belongs_to_next_window():
    start = 229.05
    turn = {"channel": "web", "start_at": start + 300, "first": 1}
    stats = schedule_metrics(
        [
            {**turn, "scheduled_at": start + 299.999},
            {**turn, "scheduled_at": start + 300},
        ],
        start,
    )
    assert stats["five_minute_windows_from_scheduled_arrival"] == {
        0: {"web": {"turns": 1, "within_3s": 1}},
        1: {"web": {"turns": 1, "within_3s": 1}},
    }
