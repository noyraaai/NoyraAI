import asyncio
from datetime import datetime, timedelta, timezone

from app.bot import _x_views_order_progress


def test_slow_drip_full_delivery_completes_before_deadline():
    item = {
        "id": "fully-delivered-order",
        "status": "processing",
        "quantity": 1000,
        "credits": 10,
        "provider": "rss",
        "provider_order_id": "provider-123",
        "provider_response": {"status": "Completed", "remains": "0"},
        "delivery_type": "slow",
        "delivery_deadline_at": datetime.now(timezone.utc) + timedelta(hours=4),
        "delivery_state": {
            "completed_views": 1000,
            "remaining_views": 0,
        },
    }

    progress = asyncio.run(_x_views_order_progress(item))

    assert progress["delivered"] == 1000
    assert progress["remaining"] == 0
    assert progress["is_completed"] is True
    assert progress["display_status"] == "Completed"


def test_refunded_slow_drip_order_stays_refunded_and_completed():
    item = {
        "id": "refunded-order",
        "status": "refunded",
        "quantity": 1000,
        "credits": 10,
        "provider": "rss",
        "provider_order_id": None,
        "provider_response": {},
        "delivery_type": "slow",
        "delivery_deadline_at": datetime.now(timezone.utc) + timedelta(hours=4),
        "delivery_state": {
            "completed_views": 0,
            "remaining_views": 1000,
        },
    }

    progress = asyncio.run(_x_views_order_progress(item))

    assert progress["is_refunded"] is True
    assert progress["is_completed"] is True
    assert progress["display_status"] == "Refunded"
