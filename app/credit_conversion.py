from __future__ import annotations

import json
import uuid

from .db import pool


CONVERSION_MINIMUM = 10
CONVERSION_FEE = 5


def calculate_gc_pc_conversion(gc_balance: int, requested: int) -> dict[str, int]:
    """Calculate a G•C to P•C conversion without mutating any balances."""
    gc_balance = max(0, int(gc_balance))
    requested = int(requested)
    if requested < CONVERSION_MINIMUM:
        raise ValueError(f"Minimum conversion is {CONVERSION_MINIMUM:,} G•C.")
    if requested > gc_balance:
        raise ValueError(f"You have only {gc_balance:,} G•C available.")
    if requested == gc_balance:
        paid_credit = requested - CONVERSION_FEE
        gc_debit = requested
    else:
        paid_credit = requested
        gc_debit = requested + CONVERSION_FEE
        if gc_debit > gc_balance:
            raise ValueError(
                f"You need {gc_debit:,} G•C for this conversion, including the {CONVERSION_FEE}-credit fee."
            )
    return {
        "requested": requested,
        "fee": CONVERSION_FEE,
        "gc_debit": gc_debit,
        "pc_credit": paid_credit,
        "gc_remaining": gc_balance - gc_debit,
    }


async def is_conversion_whitelisted(telegram_id: int) -> bool:
    return bool(await pool().fetchval(
        """SELECT EXISTS(
               SELECT 1 FROM gc_pc_conversion_whitelist w
               JOIN user_accounts u ON u.telegram_id=w.telegram_id
               WHERE w.telegram_id=$1 AND u.role='user' AND u.account_status='active'
           )""",
        int(telegram_id),
    ))


async def list_conversion_whitelist(limit: int = 100) -> list[dict]:
    rows = await pool().fetch(
        """SELECT w.telegram_id,w.added_by,w.added_at,tp.display_name,tp.username,
                  u.role,u.account_status
           FROM gc_pc_conversion_whitelist w
           LEFT JOIN telegram_profiles tp ON tp.telegram_id=w.telegram_id
           LEFT JOIN user_accounts u ON u.telegram_id=w.telegram_id
           ORDER BY w.added_at DESC LIMIT $1""",
        max(1, min(int(limit), 500)),
    )
    return [dict(row) for row in rows]


async def set_conversion_whitelist(
    telegram_id: int, *, admin_telegram_id: int, enabled: bool
) -> bool:
    telegram_id = int(telegram_id)
    async with pool().acquire() as conn:
        async with conn.transaction():
            user = await conn.fetchrow(
                """SELECT telegram_id FROM user_accounts
                   WHERE telegram_id=$1 AND role='user' AND account_status='active'""",
                telegram_id,
            )
            if enabled:
                if not user:
                    raise ValueError("Only an active ordinary Noyra user can be whitelisted.")
                row = await conn.fetchrow(
                    """INSERT INTO gc_pc_conversion_whitelist(telegram_id,added_by)
                       VALUES($1,$2) ON CONFLICT(telegram_id) DO NOTHING
                       RETURNING telegram_id""",
                    telegram_id, int(admin_telegram_id),
                )
                return bool(row)
            result = await conn.execute(
                "DELETE FROM gc_pc_conversion_whitelist WHERE telegram_id=$1",
                telegram_id,
            )
            return result.endswith(" 1")


async def get_conversion_balances(telegram_id: int) -> dict[str, int]:
    from . import repository

    async with pool().acquire() as conn:
        async with conn.transaction():
            await repository._reconcile_purchased_balance(conn, int(telegram_id))
            row = await conn.fetchrow(
                """SELECT COALESCE(balance,0) AS wallet,
                          LEAST(GREATEST(COALESCE(purchased_balance,0),0),
                                GREATEST(COALESCE(balance,0),0)) AS pc
                   FROM credit_accounts WHERE telegram_id=$1""",
                int(telegram_id),
            )
    wallet = int(row["wallet"]) if row else 0
    pc = int(row["pc"]) if row else 0
    return {"gc": max(0, wallet - pc), "pc": pc}


async def convert_gc_to_pc(
    telegram_id: int, requested: int, *, idempotency_key: str
) -> dict[str, int | bool]:
    """Atomically convert G•C to P•C with ledger-backed, idempotent accounting."""
    from . import repository

    telegram_id = int(telegram_id)
    requested = int(requested)
    key = str(idempotency_key or "").strip()
    if not key or len(key) > 120:
        raise ValueError("Invalid conversion request.")
    base_reference = f"gc-pc-convert:{telegram_id}:{key}"
    gc_reference = f"{base_reference}:gc"
    pc_reference = f"{base_reference}:pc"

    async with pool().acquire() as conn:
        async with conn.transaction():
            allowed = await conn.fetchrow(
                """SELECT w.telegram_id
                   FROM gc_pc_conversion_whitelist w
                   JOIN user_accounts u ON u.telegram_id=w.telegram_id
                   WHERE w.telegram_id=$1
                     AND u.role='user' AND u.account_status='active'
                   FOR SHARE OF w, u""",
                telegram_id,
            )
            if not allowed:
                raise ValueError("G•C to P•C conversion is not enabled for your account.")

            await repository._reconcile_purchased_balance(conn, telegram_id)
            account = await conn.fetchrow(
                """SELECT balance,purchased_balance,giftable_balance
                   FROM credit_accounts WHERE telegram_id=$1 FOR UPDATE""",
                telegram_id,
            )
            wallet = max(0, int(account["balance"])) if account else 0
            pc = min(wallet, max(0, int(account["purchased_balance"] or 0))) if account else 0
            gc = max(0, wallet - pc)

            prior = await conn.fetchrow(
                """SELECT amount,metadata FROM credit_ledger
                   WHERE reference IN ($1,$2) ORDER BY reference LIMIT 1""",
                gc_reference, pc_reference,
            )
            if prior:
                metadata = prior["metadata"] or {}
                if isinstance(metadata, str):
                    try:
                        metadata = json.loads(metadata)
                    except (TypeError, ValueError):
                        metadata = {}
                return {
                    "duplicate": True,
                    "requested": int(metadata.get("requested", requested)),
                    "fee": CONVERSION_FEE,
                    "gc_debit": int(metadata.get("gc_debit", 0)),
                    "pc_credit": int(metadata.get("pc_credit", 0)),
                    "gc_remaining": gc,
                    "pc_balance": pc,
                }

            amounts = calculate_gc_pc_conversion(gc, requested)
            conversion_id = uuid.uuid4().hex
            metadata = {
                "source": "gc_pc_conversion",
                "conversion_id": conversion_id,
                "requested": amounts["requested"],
                "fee": CONVERSION_FEE,
                "gc_debit": amounts["gc_debit"],
                "pc_credit": amounts["pc_credit"],
                "purchased_credits_used": 0,
                "bonus_credits_used": amounts["gc_debit"],
            }
            await conn.execute(
                """INSERT INTO credit_ledger(
                       telegram_id,amount,entry_type,reference,description,metadata
                   ) VALUES($1,$2,'debit',$3,$4,$5::jsonb)""",
                telegram_id, -amounts["gc_debit"], gc_reference,
                "G•C to P•C conversion and fee", json.dumps(metadata),
            )
            await conn.execute(
                """INSERT INTO credit_ledger(
                       telegram_id,amount,entry_type,reference,description,metadata
                   ) VALUES($1,$2,'credit',$3,$4,$5::jsonb)""",
                telegram_id, amounts["pc_credit"], pc_reference,
                "P•C received from G•C conversion",
                json.dumps({**metadata, "source": "admin_purchase"}),
            )
            await conn.execute(
                """UPDATE credit_accounts
                   SET balance=balance-$2+$3,
                       giftable_balance=LEAST(
                           GREATEST(COALESCE(giftable_balance,0),0)
                             + $3,
                           GREATEST(COALESCE(purchased_balance,0),0)
                             + $3
                       ),
                       updated_at=NOW()
                   WHERE telegram_id=$1""",
                telegram_id, amounts["gc_debit"], amounts["pc_credit"],
            )
            updated = await conn.fetchrow(
                """SELECT balance,purchased_balance FROM credit_accounts
                   WHERE telegram_id=$1""",
                telegram_id,
            )
            pc_after = min(int(updated["balance"]), int(updated["purchased_balance"]))
            return {
                "duplicate": False,
                **amounts,
                "pc_balance": pc_after,
            }
