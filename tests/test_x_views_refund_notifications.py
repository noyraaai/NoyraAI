from __future__ import annotations

import unittest
from unittest.mock import AsyncMock, patch

from app import x_views_refund_notifications as notifications
from app import x_views_delivery as delivery


ORDER_ID = "042e5c95-0d6d-4d85-b84b-ed1a02c8736f"


class FakePool:
    def __init__(self, *, row=None, fetchval=None, rows=None):
        self.row = row
        self.fetchval_result = fetchval
        self.rows = rows or []
        self.executed = []
        self.fetch_calls = []
        self.fetchval_calls = []

    async def fetchrow(self, query, *args):
        return self.row

    async def fetchval(self, query, *args):
        self.fetchval_calls.append((query, args))
        return self.fetchval_result

    async def fetch(self, query, *args):
        self.fetch_calls.append((query, args))
        return self.rows

    async def execute(self, query, *args):
        self.executed.append((query, args))
        return "UPDATE 1"


class RefundNotificationRecoveryTests(unittest.IsolatedAsyncioTestCase):
    async def test_already_refunded_order_is_never_refunded_again(self):
        pool = FakePool(row={"status": "refunded"})
        with patch.object(notifications.repository, "pool", return_value=pool), patch.object(
            notifications.repository, "refund_x_views_order", new=AsyncMock()
        ) as refund, patch.object(
            notifications.repository, "reconcile_x_views_refund_wallet", new=AsyncMock(return_value=False)
        ) as reconcile:
            result = await notifications.refund_state(ORDER_ID, reason="recovery")

        self.assertEqual(result, "already_refunded")
        refund.assert_not_awaited()
        reconcile.assert_awaited_once_with(ORDER_ID)
        self.assertEqual(pool.executed, [])

    async def test_missing_order_is_not_refunded(self):
        pool = FakePool(row=None)
        with patch.object(notifications.repository, "pool", return_value=pool), patch.object(
            notifications.repository, "refund_x_views_order", new=AsyncMock()
        ) as refund:
            result = await notifications.refund_state(ORDER_ID, reason="recovery")

        self.assertEqual(result, "missing")
        refund.assert_not_awaited()

    async def test_canceled_spelling_is_normalized_before_refund(self):
        pool = FakePool(row={"status": "canceled"})
        async def refund_after_normalization(order_id, *, reason):
            self.assertEqual(len(pool.executed), 1)
            self.assertIn("status='cancelled'", pool.executed[0][0])
            return True

        with patch.object(notifications.repository, "pool", return_value=pool), patch.object(
            notifications.repository, "refund_x_views_order", new=AsyncMock(side_effect=refund_after_normalization)
        ) as refund:
            result = await notifications.refund_state(ORDER_ID, reason="user canceled")

        self.assertEqual(result, "refunded")
        refund.assert_awaited_once_with(ORDER_ID, reason="user canceled")

    async def test_concurrent_refund_is_recognized_without_second_credit(self):
        pool = FakePool(row={"status": "failed"}, fetchval="refunded")
        with patch.object(notifications.repository, "pool", return_value=pool), patch.object(
            notifications.repository, "refund_x_views_order", new=AsyncMock(return_value=False)
        ) as refund, patch.object(
            notifications.repository, "reconcile_x_views_refund_wallet", new=AsyncMock(return_value=False)
        ) as reconcile:
            result = await notifications.refund_state(ORDER_ID, reason="provider failed")

        self.assertEqual(result, "already_refunded")
        refund.assert_awaited_once_with(ORDER_ID, reason="provider failed")
        reconcile.assert_awaited_once_with(ORDER_ID)

    async def test_pending_query_only_selects_recent_unnotified_terminal_orders(self):
        pool = FakePool(rows=[{"id": ORDER_ID, "status": "refunded"}])
        with patch.object(notifications.repository, "pool", return_value=pool):
            rows = await notifications.list_pending(limit=25)

        self.assertEqual(len(rows), 1)
        query, args = pool.fetch_calls[0]
        self.assertIn("failure_notified_at", query)
        self.assertIn("48 hours", query)
        self.assertEqual(args[-1], 25)

    async def test_notification_claim_is_atomic(self):
        pool = FakePool(fetchval=ORDER_ID)
        with patch.object(notifications.repository, "pool", return_value=pool):
            claimed = await notifications.claim(ORDER_ID)

        self.assertTrue(claimed)
        query, _ = pool.fetchval_calls[0]
        self.assertIn("failure_notification_claimed_at", query)
        self.assertIn("RETURNING id", query)

    async def test_failed_notification_is_scheduled_for_retry(self):
        pool = FakePool()
        with patch.object(notifications.repository, "pool", return_value=pool):
            await notifications.schedule_retry(ORDER_ID, "Telegram unavailable")

        self.assertEqual(len(pool.executed), 1)
        query, args = pool.executed[0]
        self.assertIn("failure_notification_attempts", query)
        self.assertIn("failure_notification_next_at", query)
        self.assertEqual(args[1], "Telegram unavailable")

    async def test_successful_notification_is_marked_sent(self):
        pool = FakePool()
        with patch.object(notifications.repository, "pool", return_value=pool):
            await notifications.mark_sent(ORDER_ID)

        self.assertEqual(len(pool.executed), 1)
        query, _ = pool.executed[0]
        self.assertIn("failure_notified_at", query)
        self.assertIn("failure_notification_claimed_at", query)


    async def test_existing_refund_sends_customer_cancellation_message_without_refunding_again(self):
        bot = type("Bot", (), {})()
        bot.send_message = AsyncMock()
        order = {
            "id": ORDER_ID,
            "telegram_id": 6574617187,
            "quantity": 3333,
            "credits": 34,
            "status": "refunded",
            "delivery_type": "slow",
            "provider_order_id": None,
        }
        with patch.object(delivery.refund_notifications, "claim", new=AsyncMock(return_value=True)), patch.object(
            delivery.refund_notifications, "refund_state", new=AsyncMock(return_value="already_refunded")
        ), patch.object(delivery.refund_notifications, "mark_sent", new=AsyncMock()) as mark_sent, patch.object(
            delivery.refund_notifications, "schedule_retry", new=AsyncMock()
        ) as retry, patch.object(delivery, "_edit_original_order_status", new=AsyncMock()):
            await delivery._notify_failed_order(bot, order, reason="Recovering a pending X Views refund notification")

        bot.send_message.assert_awaited_once()
        args, kwargs = bot.send_message.await_args
        self.assertEqual(args[0], 6574617187)
        self.assertIn("canceled", args[1].lower())
        self.assertIn("34 credits refunded", args[1].lower())
        mark_sent.assert_awaited_once_with(ORDER_ID)
        retry.assert_not_awaited()

    async def test_telegram_send_failure_is_queued_for_retry(self):
        bot = type("Bot", (), {})()
        bot.send_message = AsyncMock(side_effect=RuntimeError("Telegram unavailable"))
        order = {
            "id": ORDER_ID,
            "telegram_id": 6574617187,
            "quantity": 3333,
            "credits": 34,
            "status": "refunded",
            "delivery_type": "slow",
            "provider_order_id": None,
        }
        with patch.object(delivery.refund_notifications, "claim", new=AsyncMock(return_value=True)), patch.object(
            delivery.refund_notifications, "refund_state", new=AsyncMock(return_value="already_refunded")
        ), patch.object(delivery.refund_notifications, "mark_sent", new=AsyncMock()) as mark_sent, patch.object(
            delivery.refund_notifications, "schedule_retry", new=AsyncMock()
        ) as retry, patch.object(delivery, "_edit_original_order_status", new=AsyncMock()):
            await delivery._notify_failed_order(bot, order, reason="Recovering a pending X Views refund notification")

        mark_sent.assert_not_awaited()
        retry.assert_awaited_once()
        self.assertEqual(retry.await_args.args[0], ORDER_ID)
        self.assertIn("Telegram unavailable", retry.await_args.args[1])


if __name__ == "__main__":
    unittest.main()
