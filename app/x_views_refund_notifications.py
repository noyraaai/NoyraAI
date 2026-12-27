from __future__ import annotations

import uuid

from . import repository


TERMINAL_REFUND_STATUSES = ("refunded", "rejected", "failed", "cancelled", "canceled")


async def refund_state(order_id: str, *, reason: str) -> str:
    """Return refunded, already_refunded, not_refundable, or missing without double-crediting."""
    order_uuid = uuid.UUID(str(order_id))
    row = await repository.pool().fetchrow(
        "SELECT status FROM x_views_orders WHERE id=$1", order_uuid
    )
    if not row:
        return "missing"
    current_status = str(row["status"]).lower()
    if current_status == "refunded":
        await repository.reconcile_x_views_refund_wallet(str(order_uuid))
        return "already_refunded"
    if current_status == "canceled":
        # Normalize the alternate spelling accepted by the delivery worker;
        # the transactional refund routine uses the canonical DB value.
        await repository.pool().execute(
            "UPDATE x_views_orders SET status='cancelled',updated_at=NOW() WHERE id=$1 AND status='canceled'",
            order_uuid,
        )

    refunded = await repository.refund_x_views_order(str(order_uuid), reason=reason)
    if refunded:
        return "refunded"

    # Another worker may have completed the idempotent refund while this worker
    # was waiting for the row lock. Read the committed state before deciding.
    current_status = await repository.pool().fetchval(
        "SELECT status FROM x_views_orders WHERE id=$1", order_uuid
    )
    if str(current_status or "").lower() == "refunded":
        await repository.reconcile_x_views_refund_wallet(str(order_uuid))
        return "already_refunded"
    return "not_refundable"


async def list_pending(limit: int = 100, *, shard_count: int = 1, shard_index: int = 0) -> list[dict]:
    """Fetch recent terminal orders whose customer refund alert still needs delivery."""
    rows = await repository.pool().fetch(
        """SELECT id,telegram_id,quantity,credits,status,delivery_type,delivery_state,
                  provider_response,provider_order_id,order_chat_id,order_message_id
           FROM x_views_orders
           WHERE status = ANY($1::text[])
             AND COALESCE(delivery_state->>'failure_notified_at','') = ''
             AND (
                 COALESCE((delivery_state->>'failure_notification_next_at')::timestamptz,NOW()) <= NOW()
             )
             AND (
                 updated_at >= NOW() - INTERVAL '48 hours'
                 OR COALESCE((delivery_state->>'failure_notification_attempts')::integer,0) > 0
             )
             AND (
                 COALESCE((delivery_state->>'failure_notification_claimed_at')::timestamptz,'epoch'::timestamptz)
                 < NOW() - INTERVAL '10 minutes'
             )
             AND ($2::int <= 1 OR MOD(ABS(hashtextextended(id::text,0)),$2::int)=$3::int)
           ORDER BY updated_at ASC
           LIMIT $4""",
        list(TERMINAL_REFUND_STATUSES),
        max(1, int(shard_count)),
        max(0, int(shard_index)),
        max(1, min(int(limit), 300)),
    )
    return [dict(row) for row in rows]


async def claim(order_id: str) -> bool:
    """Claim one notification briefly so replicas do not send it concurrently."""
    claimed = await repository.pool().fetchval(
        """UPDATE x_views_orders
           SET delivery_state = delivery_state || jsonb_build_object(
                   'failure_notification_claimed_at', NOW()::text
               ),
               updated_at=NOW()
           WHERE id=$1
             AND status = ANY($2::text[])
             AND COALESCE(delivery_state->>'failure_notified_at','') = ''
             AND COALESCE((delivery_state->>'failure_notification_next_at')::timestamptz,NOW()) <= NOW()
             AND COALESCE(
                   (delivery_state->>'failure_notification_claimed_at')::timestamptz,
                   'epoch'::timestamptz
                 ) < NOW() - INTERVAL '10 minutes'
           RETURNING id""",
        uuid.UUID(str(order_id)),
        list(TERMINAL_REFUND_STATUSES),
    )
    return claimed is not None


async def mark_sent(order_id: str) -> None:
    await repository.pool().execute(
        """UPDATE x_views_orders
           SET delivery_state = (delivery_state
                 - 'failure_notification_claimed_at'
                 - 'failure_notification_next_at'
                 - 'failure_notification_last_error')
               || jsonb_build_object('failure_notified_at', NOW()::text),
               updated_at=NOW()
           WHERE id=$1""",
        uuid.UUID(str(order_id)),
    )


async def schedule_retry(order_id: str, error: str) -> None:
    await repository.pool().execute(
        """UPDATE x_views_orders
           SET delivery_state =
                 (delivery_state - 'failure_notification_claimed_at')
                 || jsonb_build_object(
                     'failure_notification_attempts',
                     COALESCE((delivery_state->>'failure_notification_attempts')::integer,0) + 1,
                     'failure_notification_next_at',
                     (NOW() + make_interval(mins => LEAST(
                         60,
                         5 * (COALESCE((delivery_state->>'failure_notification_attempts')::integer,0) + 1)
                     )))::text,
                     'failure_notification_last_error', LEFT($2,500)
                 ),
               updated_at=NOW()
           WHERE id=$1""",
        uuid.UUID(str(order_id)),
        str(error or "Telegram notification failed"),
    )
