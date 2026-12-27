"""The simulated account's rows (migration 136), and its orders, which are the
``simulated`` vendor's rows of ``order_attempts``."""

from __future__ import annotations

from collections.abc import AsyncIterator, Mapping, Sequence
from contextlib import asynccontextmanager
from datetime import date, datetime
from typing import Any

from psycopg.rows import dict_row

from src.server.database.pool import get_db_connection
from src.server.utils.pg_sanitize import SafeJson

VENDOR = "simulated"
_LIVE = "a.vendor = 'simulated' AND a.action = 'place'"


@asynccontextmanager
async def locked(account_id: str) -> AsyncIterator[Any]:
    """A cursor holding the account's row: whoever changes what the account
    owns takes turns here, and what it reads stays true until it commits."""
    async with get_db_connection() as conn, conn.transaction():
        async with conn.cursor(row_factory=dict_row) as cur:
            await cur.execute("SELECT account_id FROM sim_accounts WHERE account_id = %s AND closed_at IS NULL FOR UPDATE", (account_id,))
            if await cur.fetchone() is None:
                raise LookupError("the simulated account is closed")
            yield cur


async def _rows(sql: str, args: Sequence[Any], cur: Any = None) -> list[dict[str, Any]]:
    if cur is not None:
        await cur.execute(sql, args)
        return [dict(r) for r in await cur.fetchall()]
    async with get_db_connection() as conn, conn.cursor(row_factory=dict_row) as own:
        await own.execute(sql, args)
        return [dict(r) for r in await own.fetchall()]


async def _write(sql: str, args: Sequence[Any], cur: Any = None) -> int:
    if cur is not None:
        await cur.execute(sql, args)
        return cur.rowcount
    async with get_db_connection() as conn, conn.cursor() as own:
        await own.execute(sql, args)
        return own.rowcount


# --- accounts -----------------------------------------------------------------


async def create(user_id: str, *, cash: Any, opened_on: date, benchmark: str, benchmark_open: Any, settings: Mapping[str, Any], at: datetime) -> dict[str, Any] | None:
    """The new account with its opening deposit, or None when one is open."""
    async with get_db_connection() as conn, conn.transaction():
        async with conn.cursor(row_factory=dict_row) as cur:
            await cur.execute(
                """
                INSERT INTO sim_accounts (user_id, opening_cash, opened_on, benchmark, benchmark_open, settings)
                VALUES (%s, %s, %s, %s, %s, %s)
                ON CONFLICT (user_id) WHERE closed_at IS NULL DO NOTHING RETURNING *
                """,
                (user_id, cash, opened_on, benchmark, benchmark_open, SafeJson(dict(settings))),
            )
            account = await cur.fetchone()
            if account is None:
                return None
            await add_entries(str(account["account_id"]), [{"key": "opening", "at": at, "day": opened_on, "kind": "deposit", "cash": cash}], cur)
            return dict(account)


async def of_user(user_id: str) -> dict[str, Any] | None:
    found = await _rows("SELECT * FROM sim_accounts WHERE user_id = %s AND closed_at IS NULL", (user_id,))
    return found[0] if found else None


async def every_open() -> list[dict[str, Any]]:
    return await _rows("SELECT * FROM sim_accounts WHERE closed_at IS NULL ORDER BY created_at", ())


async def change(account_id: str, *, settings: Mapping[str, Any] | None = None, state: Mapping[str, Any] | None = None, automation_id: str | None = None) -> None:
    """Merge the keys given into what the account holds."""
    await _write(
        """
        UPDATE sim_accounts SET settings = settings || %s::jsonb, state = state || %s::jsonb, automation_id = COALESCE(%s, automation_id)
         WHERE account_id = %s
        """,
        (SafeJson(dict(settings or {})), SafeJson(dict(state or {})), automation_id, account_id),
    )


async def close(account_id: str) -> None:
    await _write("UPDATE sim_accounts SET closed_at = NOW() WHERE account_id = %s AND closed_at IS NULL", (account_id,))


# --- the ledger and the daily record -------------------------------------------


async def entries(account_id: str, *, before: date | None = None, cur: Any = None) -> list[dict[str, Any]]:
    """Oldest first; those of the days before ``before`` when it is given."""
    return await _rows(
        "SELECT * FROM sim_ledger WHERE account_id = %s AND day < COALESCE(%s, 'infinity'::date) ORDER BY day, at, entry_id",
        (account_id, before), cur,
    )


async def add_entries(account_id: str, rows: Sequence[Mapping[str, Any]], cur: Any = None) -> int:
    """Add the entries whose key is new; how many were."""
    added = 0
    for r in rows:
        added += await _write(
            """
            INSERT INTO sim_ledger (account_id, key, at, day, kind, symbol, qty, price, cash, attempt_id, detail)
            VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s) ON CONFLICT (account_id, key) DO NOTHING
            """,
            (account_id, r["key"], r["at"], r["day"], r["kind"], r.get("symbol"), r.get("qty") or 0, r.get("price"), r.get("cash") or 0,
             r.get("attempt_id"), SafeJson(r.get("detail") or {})), cur,
        )
    return added


async def daily(account_id: str) -> list[dict[str, Any]]:
    return await _rows("SELECT * FROM sim_daily WHERE account_id = %s ORDER BY day", (account_id,))


async def write_day(account_id: str, row: Mapping[str, Any]) -> None:
    await _write(
        """
        INSERT INTO sim_daily (account_id, day, equity, cash, benchmark, benchmark_close, detail) VALUES (%s, %s, %s, %s, %s, %s, %s)
        ON CONFLICT (account_id, day) DO NOTHING
        """,
        (account_id, row["day"], row["equity"], row["cash"], row["benchmark"], row["benchmark_close"], SafeJson(row.get("detail") or {})),
    )


# --- orders --------------------------------------------------------------------


async def open_orders(account_id: str | None = None, *, cur: Any = None) -> list[dict[str, Any]]:
    """Orders accepted and not finished, oldest first. One is among them from
    the moment it was bound, so two placed together see each other."""
    return await _rows(
        f"""
        SELECT a.*, s.account_id FROM order_attempts a JOIN sim_accounts s ON s.account_id::text = a.account_ref AND s.closed_at IS NULL
         WHERE {_LIVE} AND a.status IN ('submitting', 'working') AND (%s::text IS NULL OR a.account_ref = %s) ORDER BY a.created_at, a.attempt_id
        """,
        (account_id, account_id), cur,
    )


async def recent_orders(account_id: str, limit: int = 50) -> list[dict[str, Any]]:
    return await _rows(f"SELECT a.* FROM order_attempts a WHERE {_LIVE} AND a.account_ref = %s ORDER BY a.created_at DESC LIMIT %s", (account_id, limit))


async def placed_since(account_id: str, since: datetime, *, cur: Any = None) -> int:
    found = await _rows(
        f"SELECT count(*) AS n FROM order_attempts a WHERE {_LIVE} AND a.account_ref = %s AND a.created_at >= %s AND a.status IN ('submitting', 'working', 'filled', 'cancelled', 'expired')",
        (account_id, since), cur,
    )
    return int(found[0]["n"])


async def bind_order(attempt_id: str, account_id: str, order: Mapping[str, Any], cur: Any) -> None:
    """Which account an accepted order is of, with what the program filled in."""
    await _write("UPDATE order_attempts SET account_ref = %s, order_json = %s WHERE attempt_id = %s AND status = 'submitting'", (account_id, SafeJson(dict(order)), attempt_id), cur)


async def lock_order(attempt_id: str, cur: Any) -> dict[str, Any] | None:
    """The order, if it is still waiting to fill; nobody else can end it now."""
    found = await _rows(f"SELECT a.* FROM order_attempts a WHERE {_LIVE} AND a.attempt_id = %s AND a.status = 'working' FOR UPDATE", (attempt_id,), cur)
    return found[0] if found else None


async def end_order(attempt_id: str, status: str, cur: Any = None, *, qty: Any = None, price: Any = None, fees: Mapping[str, Any] | None = None, why: str | None = None) -> bool:
    return bool(await _write(
        """
        UPDATE order_attempts SET status = %s, filled_qty = COALESCE(%s, filled_qty), avg_fill_price = COALESCE(%s, avg_fill_price),
               fees = COALESCE(%s::jsonb, fees), failure = %s, completed_at = NOW(), updated_at = NOW()
         WHERE attempt_id = %s AND vendor = 'simulated' AND status = 'working'
        """,
        (status, qty, price, SafeJson(dict(fees)) if fees else None, SafeJson({"kind": "policy", "message": why}) if why else None, attempt_id), cur,
    ))


async def settle_interrupted() -> None:
    """Orders whose turn died before their receipt was written. One the
    account had taken goes on; one it had not never will."""
    await _write(
        """
        UPDATE order_attempts SET status = CASE WHEN account_ref IS NULL THEN 'failed' ELSE 'working' END, updated_at = NOW(),
               failure = CASE WHEN account_ref IS NULL THEN '{"kind": "interrupted", "message": "the service stopped before the order was placed"}'::jsonb END,
               completed_at = CASE WHEN account_ref IS NULL THEN NOW() END
         WHERE vendor = 'simulated' AND status = 'submitting' AND updated_at < NOW() - INTERVAL '3 minutes'
        """, (),
    )


# --- decisions -----------------------------------------------------------------


async def add_decision(account_id: str, d: Mapping[str, Any], cur: Any = None) -> str:
    sql = """
        INSERT INTO sim_decisions (account_id, symbol, action, reason, objection, wrong_if, review_on, price, benchmark_price, attempt_id, thread_id)
        VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s) RETURNING decision_id
    """
    args = (account_id, d["symbol"], d["action"], d["reason"], d["objection"], d["wrong_if"], d["review_on"], d.get("price"), d.get("benchmark_price"), d.get("attempt_id"), d.get("thread_id"))
    return str((await _rows(sql, args, cur))[0]["decision_id"])


async def decisions(account_id: str, *, limit: int = 100) -> list[dict[str, Any]]:
    """Newest first, each with what became of its order."""
    return await _rows(
        """
        SELECT d.*, a.status AS order_status, a.filled_qty, a.avg_fill_price, a.completed_at AS order_done_at
          FROM sim_decisions d LEFT JOIN order_attempts a ON a.attempt_id = d.attempt_id
         WHERE d.account_id = %s ORDER BY d.created_at DESC LIMIT %s
        """,
        (account_id, limit),
    )


async def review_decision(account_id: str, decision_id: str, review: Mapping[str, Any]) -> bool:
    return bool(await _write(
        "UPDATE sim_decisions SET review = %s, reviewed_at = NOW() WHERE account_id = %s AND decision_id::text = %s AND reviewed_at IS NULL",
        (SafeJson(dict(review)), account_id, decision_id),
    ))


# --- what its own runs cost ------------------------------------------------------


async def note_spend(user_id: str, run_ref: str, day: date, credits: float) -> None:
    """A run's cost so far. It only grows, so a late write never lowers it."""
    await _write(
        """
        INSERT INTO sim_spend (run_ref, user_id, day, credits) VALUES (%s, %s, %s, %s)
        ON CONFLICT (run_ref) DO UPDATE SET credits = GREATEST(sim_spend.credits, EXCLUDED.credits), updated_at = NOW()
        """,
        (run_ref, user_id, day, credits),
    )


async def spent(user_id: str, since: date) -> dict[date, float]:
    found = await _rows("SELECT day, sum(credits) AS credits FROM sim_spend WHERE user_id = %s AND day >= %s GROUP BY day ORDER BY day", (user_id, since))
    return {r["day"]: float(r["credits"]) for r in found}
