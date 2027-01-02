from __future__ import annotations

import unittest
from unittest.mock import AsyncMock, patch

from app import x_comments
from app.rss import RssClient


class XCommentConfigurationTests(unittest.IsolatedAsyncioTestCase):
    @patch("app.secure_config.get_x_boost_rate", new_callable=AsyncMock)
    async def test_service_ids_prices_and_limits(self, get_rate):
        get_rate.side_effect = ["20", "25"]
        self.assertEqual(x_comments.service_id("random"), 6880)
        self.assertEqual(x_comments.service_id("custom"), 6881)
        self.assertEqual(await x_comments.unit_price("random"), 20)
        self.assertEqual(await x_comments.unit_price("custom"), 25)
        self.assertEqual(x_comments.minimum("random"), 20)
        self.assertEqual(x_comments.minimum("custom"), 10)
        self.assertEqual(x_comments.COMMENTS_MAX, 1000)
        self.assertEqual(get_rate.await_args_list[0].args, ("comments_random",))
        self.assertEqual(get_rate.await_args_list[1].args, ("comments_custom",))


class RssCustomCommentsPayloadTests(unittest.IsolatedAsyncioTestCase):
    async def test_custom_comments_are_sent_newline_separated(self):
        client = RssClient()
        client.request = AsyncMock(return_value={"order": 12345})

        result = await client.add_comment_order(
            6881, "https://x.com/example/status/123", 2,
            ["First comment", "Second comment"],
        )

        self.assertEqual(result, {"order": 12345})
        client.request.assert_awaited_once_with(
            "add", service=6881, link="https://x.com/example/status/123",
            quantity=2, comments="First comment\nSecond comment",
        )

    async def test_random_order_omits_custom_comments_field(self):
        client = RssClient()
        client.request = AsyncMock(return_value={"order": 12346})

        await client.add_comment_order(
            6880, "https://x.com/example/status/123", 20,
        )

        client.request.assert_awaited_once_with(
            "add", service=6880, link="https://x.com/example/status/123",
            quantity=20,
        )

    async def test_custom_count_must_match_quantity(self):
        client = RssClient()
        with self.assertRaises(ValueError):
            await client.add_comment_order(
                6881, "https://x.com/example/status/123", 2, ["Only one"],
            )




class XCommentCheckoutPersistenceTests(unittest.IsolatedAsyncioTestCase):
    @patch("app.x_comments.pool")
    async def test_save_checkout_session_upserts_json_state(self, pool_factory):
        import json

        db = pool_factory.return_value
        db.execute = AsyncMock()
        state = {
            "stage": "confirm",
            "kind": "custom",
            "comments": ["one", "two"],
            "generation_request_ids": ["req-1", "req-2"],
        }

        await x_comments.save_checkout_session(123, state)

        db.execute.assert_awaited_once()
        args = db.execute.await_args.args
        self.assertIn("ON CONFLICT(telegram_id)", args[0])
        self.assertEqual(args[1], 123)
        self.assertEqual(json.loads(args[2]), state)

    @patch("app.x_comments.pool")
    async def test_load_checkout_session_restores_json_state(self, pool_factory):
        db = pool_factory.return_value
        db.fetchrow = AsyncMock(return_value={"state": {
            "stage": "confirm",
            "kind": "custom",
            "comments": ["saved comment"],
        }})

        restored = await x_comments.load_checkout_session(456)

        self.assertEqual(restored["stage"], "confirm")
        self.assertEqual(restored["comments"], ["saved comment"])
        db.fetchrow.assert_awaited_once()

    @patch("app.x_comments.pool")
    async def test_load_checkout_session_decodes_json_text(self, pool_factory):
        import json

        db = pool_factory.return_value
        db.fetchrow = AsyncMock(return_value={"state": json.dumps({
            "stage": "generating",
            "generated_comments": ["already generated"],
            "generation_request_ids": ["request-1"],
        })})

        restored = await x_comments.load_checkout_session(457)

        self.assertEqual(restored["stage"], "generating")
        self.assertEqual(restored["generation_request_ids"], ["request-1"])

    @patch("app.x_comments.pool")
    async def test_claim_checkout_submission_is_atomic(self, pool_factory):
        db = pool_factory.return_value
        db.fetchrow = AsyncMock(return_value={"state": {
            "stage": "submitting",
            "order_id": "stable-order-id",
            "kind": "custom",
        }})

        claimed = await x_comments.claim_checkout_submission(123, "stable-order-id")

        self.assertEqual(claimed["stage"], "submitting")
        self.assertEqual(claimed["order_id"], "stable-order-id")
        args = db.fetchrow.await_args.args
        self.assertIn("state->>'stage'='confirm'", args[0])
        self.assertEqual(args[1:], (123, "stable-order-id"))

    @patch("app.x_comments.pool")
    async def test_delete_checkout_session_clears_shared_state(self, pool_factory):
        db = pool_factory.return_value
        db.execute = AsyncMock()

        await x_comments.delete_checkout_session(789)

        self.assertIn("DELETE FROM x_comment_checkout_sessions", db.execute.await_args.args[0])
        self.assertEqual(db.execute.await_args.args[1], 789)


class XCommentCheckoutRegressionTests(unittest.TestCase):
    def test_checkout_and_generation_are_restored_from_shared_storage(self):
        from pathlib import Path

        source = (Path(__file__).resolve().parents[1] / "app" / "bot.py").read_text()
        capture = source[source.index("async def _x_comment_capture_input"):source.index("async def _notify_likes_manual_review")]
        self.assertIn("state = await _x_comment_get_state(telegram_id)", capture)
        self.assertIn('"generated_comments": generated_comments', capture)
        self.assertIn("await _x_comment_save_state(telegram_id, state)", capture)
        self.assertIn('reference=f"reply:{request_id}"', capture)
        self.assertIn('state.get("stage") in {"link", "generating"}', capture)
if __name__ == "__main__":
    unittest.main()

