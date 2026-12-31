from __future__ import annotations

import asyncio
import html
import json
import logging
import uuid

from . import repository
from .db import pool
from .credit_pricing import x_service_credits_per_unit
from .order_dedup import reject_duplicate_active_order, DuplicateActiveOrderError
from .rss import RssError, rss_client
from .the_owlet import TheOwletError, the_owlet_client
from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup

logger = logging.getLogger(__name__)

POLL_INTERVAL_SECONDS = 300
IDLE_POLL_INTERVAL_SECONDS = 300

REPOST_SERVICE_ID = 21586
REPOST_MIN = 25
REPOST_MAX = 1000
REPOST_PROVIDER = "the_owlet"
REPOST_CREDITS_PER_UNIT = 12


async def ensure_schema() -> None:
    await pool().execute("""
        CREATE TABLE IF NOT EXISTS x_repost_orders (
            id UUID PRIMARY KEY,
            telegram_id BIGINT NOT NULL REFERENCES user_accounts(telegram_id) ON DELETE CASCADE,
            post_url TEXT NOT NULL,
            quantity BIGINT NOT NULL CHECK (quantity > 0),
            credits BIGINT NOT NULL CHECK (credits > 0),
            provider TEXT NOT NULL DEFAULT 'rss',
            provider_order_id TEXT,
            status TEXT NOT NULL DEFAULT 'submitting',
            provider_response JSONB NOT NULL DEFAULT '{}'::jsonb,
            failure_reason TEXT,
            completed_notified_at TIMESTAMPTZ,
            failure_notified_at TIMESTAMPTZ,
            customer_message_chat_id BIGINT,
            customer_message_id BIGINT,
            owlet_reference_id TEXT,
            admin_reminder_sent_at TIMESTAMPTZ,
            admin_ordered_by BIGINT,
            created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
            updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
        )
    """)
    # Remove the legacy fixed regular-price CHECK. Account-specific pricing is
    # validated transactionally in reserve_order() using the live whitelist rate.
    await pool().execute("""ALTER TABLE x_repost_orders DROP CONSTRAINT IF EXISTS x_repost_orders_check""")
    await pool().execute("""ALTER TABLE x_repost_orders DROP CONSTRAINT IF EXISTS x_repost_orders_quantity_check""")
    await pool().execute("""ALTER TABLE x_repost_orders DROP CONSTRAINT IF EXISTS x_repost_orders_credits_check""")
    await pool().execute("""ALTER TABLE x_repost_orders ADD CONSTRAINT x_repost_orders_quantity_check CHECK (quantity > 0)""")
    await pool().execute("""ALTER TABLE x_repost_orders ADD CONSTRAINT x_repost_orders_credits_check CHECK (credits > 0)""")
    await pool().execute("""ALTER TABLE x_repost_orders ADD COLUMN IF NOT EXISTS customer_message_chat_id BIGINT""")
    await pool().execute("""ALTER TABLE x_repost_orders ADD COLUMN IF NOT EXISTS customer_message_id BIGINT""")
    await pool().execute("""ALTER TABLE x_repost_orders ADD COLUMN IF NOT EXISTS owlet_reference_id TEXT""")
    await pool().execute("""ALTER TABLE x_repost_orders ADD COLUMN IF NOT EXISTS admin_reminder_sent_at TIMESTAMPTZ""")
    await pool().execute("""ALTER TABLE x_repost_orders ADD COLUMN IF NOT EXISTS admin_ordered_by BIGINT""")
    await pool().execute("""
        CREATE INDEX IF NOT EXISTS ix_x_repost_orders_user_created
        ON x_repost_orders(telegram_id, created_at DESC)
    """)
    await pool().execute("""
        CREATE INDEX IF NOT EXISTS ix_x_repost_orders_status
        ON x_repost_orders(status, updated_at)
    """)


async def reserve_order(telegram_id: int, *, order_id: str, post_url: str,
                        quantity: int, credits: int, message_chat_id: int,
                        message_id: int, provider: str = "the_owlet") -> dict | None:
    telegram_id, quantity, credits = int(telegram_id), int(quantity), int(credits)
    if not REPOST_MIN <= quantity <= REPOST_MAX or credits <= 0:
        raise ValueError("Invalid repost quantity or price.")
    order_uuid = uuid.UUID(str(order_id))
    async with pool().acquire() as conn:
        async with conn.transaction():
            unit_price = await x_service_credits_per_unit(telegram_id, "reposts", conn=conn)
            if credits != quantity * unit_price:
                raise ValueError("Invalid repost price for this account.")
            existing = await conn.fetchrow(
                "SELECT id FROM x_repost_orders WHERE id=$1 FOR UPDATE", order_uuid
            )
            if existing:
                return None
            await reject_duplicate_active_order(conn, service="reposts", post_url=post_url)
            await conn.execute(
                """INSERT INTO credit_accounts(telegram_id,balance,purchased_balance,giftable_balance,updated_at)
                   VALUES($1,0,0,0,NOW()) ON CONFLICT(telegram_id) DO NOTHING""",
                telegram_id,
            )
            await repository._reconcile_purchased_balance(conn, telegram_id)
            account = await conn.fetchrow(
                """SELECT balance,purchased_balance,giftable_balance
                   FROM credit_accounts WHERE telegram_id=$1 FOR UPDATE""",
                telegram_id,
            )
            balance = int(account["balance"] or 0)
            paid = int(account["purchased_balance"] or 0)
            if balance < credits or paid < credits:
                return None
            giftable_used = min(credits, max(0, int(account["giftable_balance"] or 0)))
            await conn.execute(
                """UPDATE credit_accounts
                   SET balance=balance-$2,
                       giftable_balance=GREATEST(0,giftable_balance-$3),
                       updated_at=NOW()
                   WHERE telegram_id=$1""",
                telegram_id, credits, giftable_used,
            )
            await conn.execute(
                """INSERT INTO credit_ledger(telegram_id,amount,entry_type,reference,description,metadata)
                   VALUES($1,$2,'debit',$3,'X Repost order',$4::jsonb)""",
                telegram_id, -credits, f"xrepost:{order_uuid}",
                json.dumps({"source":"x_repost_order","order_id":str(order_uuid),
                            "purchased_credits_used":credits,
                            "giftable_credits_used":giftable_used}),
            )
            clean_provider = str(provider or "rss").strip().lower()
            if clean_provider not in {"rss", "the_owlet"}:
                raise ValueError("Unsupported repost provider.")
            row = await conn.fetchrow(
                """INSERT INTO x_repost_orders(
                       id,telegram_id,post_url,quantity,credits,status,provider,
                       customer_message_chat_id,customer_message_id
                   ) VALUES($1,$2,$3,$4,$5,'submitting',$6,$7,$8) RETURNING *""",
                order_uuid, telegram_id, post_url, quantity, credits, clean_provider,
                int(message_chat_id), int(message_id),
            )
            return dict(row)


async def update_order(order_id: str, *, status: str, provider_order_id: str | None = None,
                       provider_response: dict | None = None, failure_reason: str | None = None) -> None:
    await pool().execute(
        """UPDATE x_repost_orders
           SET status=$2,
               provider_order_id=COALESCE($3,provider_order_id),
               provider_response=$4::jsonb,
               failure_reason=COALESCE($5,failure_reason),
               updated_at=NOW()
           WHERE id=$1""",
        uuid.UUID(str(order_id)), status, provider_order_id,
        json.dumps(provider_response or {}), failure_reason,
    )


async def get_order(order_id: str) -> dict | None:
    row = await pool().fetchrow(
        "SELECT * FROM x_repost_orders WHERE id=$1", uuid.UUID(str(order_id))
    )
    return dict(row) if row else None


async def attach_manual_provider_ids(
    order_id: str, *, owlet_reference_id: str, api_order_id: str, admin_id: int
) -> bool:
    reference = str(owlet_reference_id).strip()
    api_id = str(api_order_id).strip()
    if not reference or not reference.isalnum() or not api_id.isdigit():
        raise ValueError("Enter an alphanumeric Owlet reference and numeric API order number.")
    result = await pool().execute(
        """UPDATE x_repost_orders
           SET status='processing', provider='the_owlet', provider_order_id=$2,
               owlet_reference_id=$3, admin_ordered_by=$4,
               admin_reminder_sent_at=COALESCE(admin_reminder_sent_at,NOW()),
               provider_response=COALESCE(provider_response,'{}'::jsonb) || $5::jsonb,
               failure_reason=NULL, updated_at=NOW()
           WHERE id=$1 AND status='pending' AND provider_order_id IS NULL""",
        uuid.UUID(str(order_id)), api_id, reference, int(admin_id),
        json.dumps({"service_id": REPOST_SERVICE_ID, "manual_admin_order": True}),
    )
    return str(result).endswith(" 1")


async def refund_order(order_id: str, *, reason: str) -> bool:
    order_uuid = uuid.UUID(str(order_id))
    async with pool().acquire() as conn:
        async with conn.transaction():
            order = await conn.fetchrow(
                "SELECT * FROM x_repost_orders WHERE id=$1 FOR UPDATE", order_uuid
            )
            if not order or order["status"] == "refunded":
                return False
            if order["status"] not in {"failed", "rejected", "cancelled"}:
                return False
            debit = await conn.fetchrow(
                "SELECT metadata FROM credit_ledger WHERE reference=$1",
                f"xrepost:{order_uuid}",
            )
            metadata = debit["metadata"] if debit else {}
            if isinstance(metadata, str):
                try:
                    metadata = json.loads(metadata)
                except (TypeError, ValueError):
                    metadata = {}
            giftable_used = int((metadata or {}).get("giftable_credits_used", 0))
            inserted = await conn.fetchrow(
                """INSERT INTO credit_ledger(telegram_id,amount,entry_type,reference,description,metadata)
                   VALUES($1,$2,'credit',$3,'X Repost order refund',$4::jsonb)
                   ON CONFLICT(reference) DO NOTHING RETURNING id""",
                int(order["telegram_id"]), int(order["credits"]),
                f"xrepost-refund:{order_uuid}",
                json.dumps({"source":"x_repost_refund","order_id":str(order_uuid),
                            "purchased_credits_restored":int(order["credits"]),
                            "giftable_credits_restored":giftable_used,"reason":str(reason)[:300]}),
            )
            if not inserted:
                await conn.execute(
                    "UPDATE x_repost_orders SET status='refunded',updated_at=NOW() WHERE id=$1",
                    order_uuid,
                )
                return True
            await conn.execute(
                """UPDATE credit_accounts
                   SET balance=balance+$2,
                       purchased_balance=COALESCE(purchased_balance,0)+$2,
                       giftable_balance=LEAST(balance+$2,giftable_balance+$3),
                       updated_at=NOW()
                   WHERE telegram_id=$1""",
                int(order["telegram_id"]), int(order["credits"]), giftable_used,
            )
            await conn.execute(
                """UPDATE x_repost_orders
                   SET status='refunded',failure_reason=$2,updated_at=NOW() WHERE id=$1""",
                order_uuid, str(reason)[:500],
            )
            return True


async def mark_failure_notified(order_id: str) -> None:
    await pool().execute(
        """UPDATE x_repost_orders SET failure_notified_at=NOW()
           WHERE id=$1 AND failure_notified_at IS NULL""",
        uuid.UUID(str(order_id)),
    )


async def list_orders(telegram_id: int, *, limit: int = 20) -> list[dict]:
    rows = await pool().fetch(
        """SELECT * FROM x_repost_orders WHERE telegram_id=$1
           ORDER BY created_at DESC LIMIT $2""",
        int(telegram_id), max(1, min(10000, int(limit))),
    )
    return [dict(row) for row in rows]


def _notification_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[[
        InlineKeyboardButton(style="success", text="My Dashboard", callback_data="user_dashboard:open"),
        InlineKeyboardButton(style="success", text="My Orders", callback_data="xrepost:orders"),
    ]])


async def _edit_original_order_message(bot, order: dict, body: str, *, reply_markup=None) -> bool:
    chat_id = order.get("customer_message_chat_id")
    message_id = order.get("customer_message_id")
    if not chat_id or not message_id:
        return False
    try:
        await bot.edit_message_text(
            body, chat_id=int(chat_id), message_id=int(message_id),
            parse_mode="HTML", reply_markup=reply_markup or _notification_keyboard(),
            disable_web_page_preview=True,
        )
        return True
    except Exception:
        logger.info("[%s] Could not edit original order message %s; sending fallback",
                    "REPOST", str(order.get("id", ""))[:8], exc_info=True)
        return False


async def _notify(bot, order: dict, *, completed: bool) -> None:
    telegram_id = int(order["telegram_id"])
    quantity = int(order["quantity"])
    credits = int(order["credits"])
    order_id = str(order["id"])
    short_id = order_id[:8].upper()
    status = str(order.get("status") or "").lower()
    post_url = str(order.get("post_url") or "").strip()
    linked_service = (
        f'<a href="{html.escape(post_url, quote=True)}">𝕏 Repost</a>'
        if post_url else "𝕏 Repost"
    )

    if completed:
        body = (
            "<code>𝕏 Repost Order Completed</code>\n\n"
            f"Your {linked_service} order has been successfully completed!\n\n"
            f"Order ID: <code>{short_id}</code>\n"
            f"Quantity: <code>{quantity:,} reposts</code>\n"
            f"Credits used: <code>{credits:,} credits</code>\n\n"
            "<code>Completed</code>\n"
            "Thank you for using Noyra!"
        )
        # Match X Views: original-message edits never replace standalone alerts.
        try:
            await _edit_original_order_message(bot, order, body)
        except Exception:
            logger.warning("Could not edit original order message %s", short_id, exc_info=True)
        await bot.send_message(
            telegram_id, body, parse_mode="HTML",
            reply_markup=_notification_keyboard(), disable_web_page_preview=True,
        )
        await pool().execute(
            """UPDATE x_repost_orders SET completed_notified_at=NOW()
               WHERE id=$1 AND completed_notified_at IS NULL""", uuid.UUID(order_id)
        )
        return

    refunded = status == "refunded"
    if not refunded:
        refunded = await refund_order(order_id, reason=str(order.get("failure_reason") or "Provider failed"))
    cancelled = status == "cancelled" or "cancelled" in str(order.get("failure_reason") or "").lower()
    title = "𝕏 Repost Order Cancelled" if cancelled else "𝕏 Repost Order Failed"
    intro = "Your order was cancelled by the provider." if cancelled else "Unfortunately, your repost order could not be completed."
    if refunded:
        body = (
            f"<code>{title}</code>\n\n{intro}\n\n"
            f"Order ID: <code>{short_id}</code>\n"
            f"Quantity: <code>{quantity:,} reposts</code>\n"
            f"Order cost: <code>{credits:,} credits</code>\n\n"
            f"<code>{credits:,} credits refunded</code>\n"
            "Your credits have been returned to your balance."
        )
    else:
        body = (
            "<code>𝕏 Repost Refund Update</code>\n\n"
            "Your order failed, but we couldn't automatically confirm the refund.\n\n"
            f"Order ID: <code>{short_id}</code>\n"
            f"Refund amount: <code>{credits:,} credits</code>\n\n"
            "<code>Under review</code>\n"
            "Our team has been notified. Your refund is being reviewed. Please contact support if needed."
        )
    # Match X Views: original-message edits never replace standalone alerts.
    try:
        await _edit_original_order_message(bot, order, body)
    except Exception:
        logger.warning("Could not edit original order message %s", short_id, exc_info=True)
    await bot.send_message(
        telegram_id, body, parse_mode="HTML",
        reply_markup=_notification_keyboard(), disable_web_page_preview=True,
    )
    await pool().execute(
        """UPDATE x_repost_orders SET failure_notified_at=NOW()
           WHERE id=$1 AND failure_notified_at IS NULL""", uuid.UUID(order_id)
    )

async def submit_fallback_after_cancel(order_id: str) -> bool:
    """Submit the next eligible Owlet or RSS repost service after cancellation.

    A DB row lock and the submitting state ensure only one replica can claim a
    fallback. Ambiguous provider outcomes are never retried automatically.
    """
    order_uuid = uuid.UUID(str(order_id))
    fallback_services = (
        (6227, 10, 10000, "the_owlet"),
        (6887, 50, 2000, "rss"),
    )

    while True:
        async with pool().acquire() as conn:
            async with conn.transaction():
                row = await conn.fetchrow(
                    "SELECT * FROM x_repost_orders WHERE id=$1 FOR UPDATE",
                    order_uuid,
                )
                if not row or str(row["status"]).lower() not in {"cancelled", "fallback_pending"}:
                    return False
                raw_response = row["provider_response"] or {}
                if isinstance(raw_response, str):
                    try:
                        raw_response = json.loads(raw_response)
                    except (TypeError, ValueError):
                        raw_response = {}
                response_data = dict(raw_response) if isinstance(raw_response, dict) else {}
                history = list(response_data.get("fallback_history") or [])
                current_service = int(response_data.get("service_id") or (
                    REPOST_SERVICE_ID if str(row["provider"] or "").lower() == "the_owlet" else 0
                ))
                attempted = {
                    int(item.get("service_id"))
                    for item in history
                    if isinstance(item, dict) and str(item.get("service_id", "")).isdigit()
                }
                if current_service:
                    attempted.add(current_service)
                    if not any(
                        isinstance(item, dict) and int(item.get("service_id") or 0) == current_service
                        for item in history
                    ):
                        history.append({
                            "service_id": current_service,
                            "provider_order_id": str(row["provider_order_id"] or ""),
                            "status": "cancelled",
                        })

                quantity = int(row["quantity"])
                next_service = next(
                    (
                        (service_id, minimum, maximum, provider_name)
                        for service_id, minimum, maximum, provider_name in fallback_services
                        if service_id not in attempted and minimum <= quantity <= maximum
                    ),
                    None,
                )
                if next_service is None:
                    response_data["fallback_history"] = history
                    response_data["fallback_exhausted"] = True
                    await conn.execute(
                        """UPDATE x_repost_orders
                           SET status='cancelled', provider_response=$2::jsonb,
                               failure_reason='All eligible X Repost providers were cancelled or unavailable.',
                               updated_at=NOW()
                           WHERE id=$1 AND status IN ('cancelled','fallback_pending')""",
                        order_uuid, json.dumps(response_data),
                    )
                    return False

                service_id, minimum, maximum, provider_name = next_service
                history.append({
                    "service_id": service_id,
                    "status": "submitting",
                    "minimum": minimum,
                    "maximum": maximum,
                })
                response_data["fallback_history"] = history
                response_data["service_id"] = service_id
                await conn.execute(
                    """UPDATE x_repost_orders
                       SET status='submitting', provider=$3,
                           provider_order_id=NULL, provider_response=$2::jsonb,
                           failure_reason=NULL, updated_at=NOW()
                       WHERE id=$1 AND status IN ('cancelled','fallback_pending')""",
                    order_uuid, json.dumps(response_data), provider_name,
                )
                post_url = str(row["post_url"])
                quantity = int(row["quantity"])

        try:
            response = (
                await the_owlet_client.add_order(service_id, post_url, quantity)
                if provider_name == "the_owlet"
                else await rss_client.add_order(service_id, post_url, quantity)
            )
            payload = response if isinstance(response, dict) else {"response": str(response)[:500]}
            provider_id = str(payload.get("order") or payload.get("order_id") or "").strip()
            if not provider_id:
                response_data["fallback_history"] = history
                response_data["fallback_history"][-1]["status"] = "checking"
                response_data["fallback_history"][-1]["response"] = payload
                await update_order(
                    str(order_uuid), status="checking", provider_response=response_data,
                    failure_reason=f"{provider_name} service {service_id} returned no order ID; manual verification required.",
                )
                return False

            response_data["fallback_history"][-1]["status"] = "processing"
            response_data["fallback_history"][-1]["provider_order_id"] = provider_id
            response_data["fallback_history"][-1]["response"] = payload
            await update_order(
                str(order_uuid), status="processing", provider_order_id=provider_id,
                provider_response={**payload, "service_id": service_id, "fallback_history": history},
            )
            logger.info("[REPOST] Order %s moved to %s fallback service %s (provider order %s)",
                        str(order_uuid)[:8], provider_name, service_id, provider_id)
            return True
        except (TheOwletError, RssError) as exc:
            if exc.uncertain:
                response_data["fallback_history"][-1]["status"] = "checking"
                response_data["fallback_history"][-1]["error"] = str(exc)[:300]
                await update_order(
                    str(order_uuid), status="checking", provider_response=response_data,
                    failure_reason=f"{provider_name} service {service_id} submission outcome is uncertain; manual verification required.",
                )
                return False
            response_data["fallback_history"][-1]["status"] = "rejected"
            response_data["fallback_history"][-1]["error"] = str(exc)[:300]
            async with pool().acquire() as conn:
                async with conn.transaction():
                    row = await conn.fetchrow(
                        "SELECT status FROM x_repost_orders WHERE id=$1 FOR UPDATE", order_uuid
                    )
                    if not row or str(row["status"]).lower() != "submitting":
                        return False
                    await conn.execute(
                        """UPDATE x_repost_orders
                           SET status='fallback_pending', provider_response=$2::jsonb,
                               failure_reason=$3, updated_at=NOW()
                           WHERE id=$1""",
                        order_uuid, json.dumps({**response_data, "service_id": service_id}),
                        f"{provider_name} service {service_id} rejected the fallback: {str(exc)[:300]}",
                    )
            # Keep the order non-terminal until every eligible fallback is exhausted.
            continue
        except Exception as exc:
            logger.exception("[REPOST] Fallback submission outcome uncertain for %s", str(order_uuid)[:8])
            response_data["fallback_history"][-1]["status"] = "checking"
            response_data["fallback_history"][-1]["error"] = str(exc)[:300]
            await update_order(
                str(order_uuid), status="checking", provider_response=response_data,
                failure_reason=f"{provider_name} service {service_id} submission outcome is uncertain; manual verification required.",
            )
            return False


async def repost_delivery_worker(bot) -> None:
    while True:
        has_work = False
        try:
            rows = await pool().fetch(
                """SELECT * FROM x_repost_orders
                   WHERE status='fallback_pending'
                      OR (status IN ('processing','pending','in_progress','partial')
                          AND provider_order_id IS NOT NULL
                          AND updated_at<NOW()-INTERVAL '45 seconds')
                      OR (status IN ('failed','rejected','cancelled','refunded')
                          AND failure_notified_at IS NULL)
                      OR (status='completed' AND completed_notified_at IS NULL)
                   ORDER BY updated_at LIMIT 100"""
            )
            has_work = bool(rows)
            for raw in rows:
                order = dict(raw)
                order_id = str(order["id"])
                status = str(order["status"]).lower()
                if status == "fallback_pending":
                    await submit_fallback_after_cancel(order_id)
                    continue
                if status in {"failed", "rejected", "cancelled", "refunded"}:
                    try:
                        await _notify(bot, order, completed=False)
                    except Exception:
                        logger.exception("[REPOST] Failed-order notification failed for %s", order_id[:8])
                    continue
                if status == "completed":
                    try:
                        await _notify(bot, order, completed=True)
                    except Exception:
                        logger.exception("[REPOST] Completion notification failed for %s", order_id[:8])
                    continue
                provider_id = str(order.get("provider_order_id") or "").strip()
                if not provider_id:
                    continue
                try:
                    provider = str(order.get("provider") or "rss").strip().lower()
                    if provider == "the_owlet":
                        response = await the_owlet_client.order_status(provider_id)
                    else:
                        # Legacy rows have provider='rss' and must remain on RSS.
                        response = await rss_client.order_status(provider_id)
                    if not isinstance(response, dict):
                        continue
                    raw_status = str(response.get("status") or "").strip().lower().replace(" ", "_").replace("-", "_")
                    normalized = {"complete": "completed", "success": "completed", "successful": "completed",
                                  "finished": "completed", "canceled": "cancelled", "in_process": "processing",
                                  "inprogress": "in_progress"}.get(raw_status, raw_status)
                    if normalized in {"completed", "processing", "pending", "in_progress", "partial", "failed", "rejected", "cancelled"}:
                        previous_response = order.get("provider_response") or {}
                        if isinstance(previous_response, str):
                            try:
                                previous_response = json.loads(previous_response)
                            except (TypeError, ValueError):
                                previous_response = {}
                        if not isinstance(previous_response, dict):
                            previous_response = {}
                        next_status = (
                            "fallback_pending"
                            if normalized == "cancelled"
                            and (provider == "the_owlet" or bool(previous_response.get("fallback_history")))
                            else normalized
                        )
                        await update_order(
                            order_id, status=next_status,
                            provider_response={
                                **response,
                                "service_id": int(previous_response.get("service_id") or REPOST_SERVICE_ID),
                                **({"fallback_history": previous_response.get("fallback_history", [])}
                                   if previous_response.get("fallback_history") else {}),
                            },
                            failure_reason=(f"Provider status: {normalized}" if normalized in {"failed", "rejected", "cancelled"} else None),
                        )
                        if next_status == "fallback_pending":
                            await submit_fallback_after_cancel(order_id)
                except (RssError, TheOwletError):
                    logger.info("[REPOST] Provider status check unavailable for %s", order_id[:8])
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.exception("[REPOST] Delivery worker cycle failed")
            has_work = True
        await asyncio.sleep(POLL_INTERVAL_SECONDS if has_work else IDLE_POLL_INTERVAL_SECONDS)
