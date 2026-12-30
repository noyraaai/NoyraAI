from app.x_views_delivery import (
    _slow_drip_batch_interval_seconds,
    _slow_drip_batch_plan,
    _slow_drip_batch_schedule_seconds,
)


def test_two_thousand_views_over_24_hours_are_spread_across_the_window():
    plan = _slow_drip_batch_plan(2_000, 24 * 60 * 60)

    assert sum(plan) == 2_000
    assert len(plan) == 8
    assert all(batch >= 100 for batch in plan)
    schedule = _slow_drip_batch_schedule_seconds(24 * 60 * 60, len(plan))
    assert schedule[0] == 0
    assert schedule[-1] == 24 * 60 * 60 - 300
    assert all(right - left >= 300 for left, right in zip(schedule, schedule[1:]))


def test_minimum_quantity_does_not_create_invalid_tiny_batches():
    assert _slow_drip_batch_plan(100, 2 * 60 * 60) == [100]


def test_two_hundred_views_can_be_split_without_subminimum_batches():
    assert sorted(_slow_drip_batch_plan(200, 2 * 60 * 60)) == [100, 100]


def test_large_order_has_no_provider_quantity_cap_and_exact_sum():
    plan = _slow_drip_batch_plan(20_000_000, 30 * 24 * 60 * 60)

    assert sum(plan) == 20_000_000
    assert len(plan) <= 480
    assert all(batch >= 100 for batch in plan)


def test_schedule_spans_long_duration_without_90_minute_cap():
    duration = 30 * 24 * 60 * 60
    schedule = _slow_drip_batch_schedule_seconds(duration, 20)

    assert schedule[-1] == duration - 300
    assert max(right - left for left, right in zip(schedule, schedule[1:])) > 90 * 60
    assert _slow_drip_batch_interval_seconds(duration, 20) > 90 * 60
