import asyncio
from datetime import datetime, timedelta, timezone

from app import x_views_delivery


def test_overdue_slow_drip_recovery_uses_worker_poll_intervals():
    offsets = x_views_delivery._slow_drip_recovery_schedule_seconds(
        0, 4, overdue=True,
    )

    assert offsets == [0, 300, 600, 900]


def test_slow_drip_recovery_spans_remaining_delivery_window():
    offsets = x_views_delivery._slow_drip_recovery_schedule_seconds(
        24 * 60 * 60, 4,
    )

    assert len(offsets) == 4
    assert offsets[0] == 0
    assert offsets[-1] <= 24 * 60 * 60 - 300
    assert all(right - left >= 300 for left, right in zip(offsets, offsets[1:]))



def test_recovery_schedule_respects_short_remaining_window():
    remaining_window = 78 * 60
    offsets = x_views_delivery._slow_drip_recovery_schedule_seconds(
        remaining_window, 2,
    )

    assert offsets == [0, remaining_window - 300]


def test_recovery_schedule_does_not_apply_new_order_two_hour_minimum():
    offsets = x_views_delivery._slow_drip_recovery_schedule_seconds(
        78 * 60, 4,
    )

    assert len(offsets) == 4
    assert offsets[-1] <= 78 * 60 - 300
    assert all(right - left >= 300 for left, right in zip(offsets, offsets[1:]))


def test_valid_but_out_of_window_schedule_is_rebased(monkeypatch):
    updates = []

    async def fetch_status(provider, provider_order_id):
        return {"status": "completed", "remains": 0}

    async def update_delivery_state(order_id, **kwargs):
        updates.append((order_id, kwargs))

    async def submit_batch(*args, **kwargs):
        raise AssertionError("A future recovered slot must not submit early")

    monkeypatch.setattr(x_views_delivery, "_fetch_status", fetch_status)
    monkeypatch.setattr(
        x_views_delivery.repository, "update_x_views_delivery_state",
        update_delivery_state,
    )
    monkeypatch.setattr(x_views_delivery, "_submit_batch", submit_batch)

    now = datetime.now(timezone.utc)
    deadline = now + timedelta(minutes=78)
    anchor = now - timedelta(minutes=1)
    order = {
        "id": "out-of-window-order",
        "status": "processing",
        "delivery_type": "slow",
        "provider": "rss",
        "provider_order_id": "existing-provider-order",
        "quantity": 1000,
        "delivery_deadline_at": deadline,
        "delivery_next_batch_at": anchor + timedelta(seconds=6900),
        "delivery_state": {
            "total_views": 1000,
            "completed_views": 867,
            "remaining_views": 133,
            "remaining_batch_plan": [133],
            "batches": [
                {
                    "number": 1, "quantity": 300, "provider": "rss",
                    "provider_order_id": "provider-order-1", "status": "completed",
                    "completed_at": (now - timedelta(minutes=4)).isoformat(),
                    "delivered_quantity": 300, "undelivered_quantity": 0,
                },
                {
                    "number": 2, "quantity": 266, "provider": "rss",
                    "provider_order_id": "provider-order-2", "status": "completed",
                    "completed_at": (now - timedelta(minutes=3)).isoformat(),
                    "delivered_quantity": 266, "undelivered_quantity": 0,
                },
                {
                    "number": 3, "quantity": 301, "provider": "rss",
                    "provider_order_id": "existing-provider-order", "status": "completed",
                    "completed_at": (now - timedelta(minutes=2)).isoformat(),
                    "delivered_quantity": 301, "undelivered_quantity": 0,
                },
            ],
            "batch_schedule_seconds": [0, 0, 0, 6900],
            "batch_schedule_anchor_at": anchor.isoformat(),
        },
    }

    asyncio.run(x_views_delivery._process_slow_order(None, order))

    assert updates
    state = updates[-1][1]["delivery_state"]
    next_batch_at = updates[-1][1]["next_batch_at"]
    assert state["batch_schedule_seconds"][-1] <= 78 * 60 - 300
    assert now < next_batch_at <= deadline - timedelta(minutes=5)


def test_legacy_order_rebuilds_missing_schedule_without_resubmitting(monkeypatch):
    updates = []

    async def fetch_status(provider, provider_order_id):
        assert provider == "rss"
        assert provider_order_id == "existing-provider-order"
        return {"status": "completed", "remains": 0}

    async def update_delivery_state(order_id, **kwargs):
        updates.append((order_id, kwargs))

    async def submit_batch(*args, **kwargs):
        raise AssertionError("Schedule recovery must not submit a provider batch")

    monkeypatch.setattr(x_views_delivery, "_fetch_status", fetch_status)
    monkeypatch.setattr(
        x_views_delivery.repository, "update_x_views_delivery_state",
        update_delivery_state,
    )
    monkeypatch.setattr(x_views_delivery, "_submit_batch", submit_batch)

    now = datetime.now(timezone.utc)
    order = {
        "id": "legacy-order-1",
        "status": "processing",
        "delivery_type": "slow",
        "provider": "rss",
        "provider_order_id": "existing-provider-order",
        "quantity": 300,
        "delivery_duration_seconds": 24 * 60 * 60,
        "delivery_started_at": now - timedelta(hours=1),
        "delivery_deadline_at": now + timedelta(hours=23),
        "delivery_next_batch_at": now + timedelta(hours=23),
        "delivery_state": {
            "total_views": 300,
            "completed_views": 0,
            "remaining_views": 200,
            "batch_plan": [100, 100, 100],
            "remaining_batch_plan": [100, 100],
            "batches": [{
                "number": 1,
                "quantity": 100,
                "provider": "rss",
                "provider_order_id": "existing-provider-order",
                "status": "processing",
            }],
            "batch_schedule_seconds": [],
            "batch_schedule_anchor_at": None,
        },
    }

    asyncio.run(x_views_delivery._process_slow_order(None, order))

    assert updates
    state = updates[-1][1]["delivery_state"]
    assert len(state["batches"]) == 1
    assert state["batches"][0]["provider_order_id"] == "existing-provider-order"
    assert state["batch_schedule_anchor_at"]
    assert len(state["batch_schedule_seconds"]) == 3
    assert state["batch_schedule_seconds"][1] > 0
    assert updates[-1][1]["next_batch_at"] > now


def test_overdue_saved_slot_is_submitted_instead_of_rebased_again(monkeypatch):
    updates = []
    submitted = []

    async def fetch_status(provider, provider_order_id):
        return {"status": "completed", "remains": 0}

    async def update_delivery_state(order_id, **kwargs):
        updates.append((order_id, kwargs))

    async def submit_batch(post_url, quantity, preferred_provider):
        submitted.append((post_url, quantity, preferred_provider))
        return "rss", "new-provider-order", {"order": "new-provider-order"}

    monkeypatch.setattr(x_views_delivery, "_fetch_status", fetch_status)
    monkeypatch.setattr(
        x_views_delivery.repository, "update_x_views_delivery_state",
        update_delivery_state,
    )
    monkeypatch.setattr(x_views_delivery, "_submit_batch", submit_batch)

    now = datetime.now(timezone.utc)
    anchor = now - timedelta(hours=1)
    order = {
        "id": "overdue-slot-order",
        "status": "processing",
        "delivery_type": "slow",
        "provider": "rss",
        "provider_order_id": "existing-provider-order",
        "post_url": "https://x.com/example/status/123",
        "quantity": 300,
        "delivery_deadline_at": now + timedelta(hours=1),
        "delivery_state": {
            "total_views": 300,
            "completed_views": 200,
            "remaining_views": 100,
            "remaining_batch_plan": [100],
            "batches": [{
                "number": 1,
                "quantity": 200,
                "provider": "rss",
                "provider_order_id": "existing-provider-order",
                "status": "completed",
                "completed_at": (now - timedelta(hours=1)).isoformat(),
                "delivered_quantity": 200,
                "undelivered_quantity": 0,
            }],
            "batch_schedule_seconds": [0, 300],
            "batch_schedule_anchor_at": anchor.isoformat(),
        },
    }

    asyncio.run(x_views_delivery._process_slow_order(None, order))

    assert submitted == [(order["post_url"], 100, "rss")]
    assert updates
    saved_state = updates[-1][1]["delivery_state"]
    assert saved_state["batches"][-1]["provider_order_id"] == "new-provider-order"
    assert updates[-1][1]["status"] == "processing"


def test_expired_delivery_window_submits_overdue_batch_immediately(monkeypatch):
    updates = []
    submitted = []

    async def fetch_status(provider, provider_order_id):
        return {"status": "completed", "remains": 0}

    async def update_delivery_state(order_id, **kwargs):
        updates.append((order_id, kwargs))

    async def submit_batch(post_url, quantity, preferred_provider):
        submitted.append((post_url, quantity, preferred_provider))
        return "rss", "expired-window-recovery-order", {"order": "expired-window-recovery-order"}

    monkeypatch.setattr(x_views_delivery, "_fetch_status", fetch_status)
    monkeypatch.setattr(
        x_views_delivery.repository, "update_x_views_delivery_state",
        update_delivery_state,
    )
    monkeypatch.setattr(x_views_delivery, "_submit_batch", submit_batch)

    now = datetime.now(timezone.utc)
    anchor = now - timedelta(minutes=30)
    deadline = now - timedelta(minutes=30)
    order = {
        "id": "expired-window-order",
        "status": "processing",
        "delivery_type": "slow",
        "provider": "rss",
        "provider_order_id": "existing-provider-order",
        "post_url": "https://x.com/example/status/456",
        "quantity": 200,
        "delivery_deadline_at": deadline,
        "delivery_next_batch_at": now + timedelta(minutes=30),
        "delivery_state": {
            "total_views": 200,
            "completed_views": 100,
            "remaining_views": 100,
            "remaining_batch_plan": [100],
            "batches": [{
                "number": 1,
                "quantity": 100,
                "provider": "rss",
                "provider_order_id": "existing-provider-order",
                "status": "completed",
                "completed_at": (now - timedelta(minutes=31)).isoformat(),
                "delivered_quantity": 100,
                "undelivered_quantity": 0,
            }],
            "batch_schedule_seconds": [0, 3600],
            "batch_schedule_anchor_at": anchor.isoformat(),
        },
    }

    asyncio.run(x_views_delivery._process_slow_order(None, order))

    assert submitted == [(order["post_url"], 100, "rss")]
    assert updates
    saved_state = updates[-1][1]["delivery_state"]
    assert saved_state["batches"][-1]["provider_order_id"] == "expired-window-recovery-order"
