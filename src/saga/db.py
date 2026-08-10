"""Pool + schema + seed helpers."""

from __future__ import annotations

import importlib.resources

import asyncpg

from .config import Settings


async def create_pool(settings: Settings) -> asyncpg.Pool:
    return await asyncpg.create_pool(settings.pg_dsn, min_size=2, max_size=10)


async def apply_schema(pool: asyncpg.Pool) -> None:
    sql = importlib.resources.files("saga").joinpath("schema.sql").read_text()
    async with pool.acquire() as conn:
        await conn.execute(sql)


async def seed(pool: asyncpg.Pool, account_balance: int = 1_000_000, stock: int = 1000) -> None:
    async with pool.acquire() as conn:
        await conn.execute("TRUNCATE sagas, saga_steps, accounts, inventory")
        await conn.execute("INSERT INTO accounts (id, balance) VALUES ('acct-1', $1)", account_balance)
        await conn.execute("INSERT INTO inventory (sku, available) VALUES ('SKU-1', $1)", stock)


async def invariants(pool: asyncpg.Pool, start_balance: int, start_stock: int) -> dict:
    """Consistency oracle: for every saga, state matches applied effects, and
    global conservation holds (money + reserved stock accounted for)."""
    async with pool.acquire() as conn:
        completed = await conn.fetchval("SELECT count(*) FROM sagas WHERE state='completed'")
        compensated = await conn.fetchval("SELECT count(*) FROM sagas WHERE state='compensated'")
        inflight = await conn.fetchval("SELECT count(*) FROM sagas WHERE state='started'")
        bal = await conn.fetchval("SELECT balance FROM accounts WHERE id='acct-1'")
        inv = await conn.fetchrow("SELECT available, reserved FROM inventory WHERE sku='SKU-1'")
        # completed sagas each debited amount + reserved qty; compensated restored both
        spent = await conn.fetchval(
            "SELECT COALESCE(sum(amount_cents),0) FROM sagas WHERE state='completed'")
        taken = await conn.fetchval("SELECT COALESCE(sum(qty),0) FROM sagas WHERE state='completed'")
    money_ok = (bal + spent == start_balance)
    stock_ok = (inv["available"] + inv["reserved"] == start_stock)
    reserved_ok = (inv["reserved"] == taken)
    return {
        "completed": completed, "compensated": compensated, "inflight": inflight,
        "balance": bal, "reserved": inv["reserved"], "available": inv["available"],
        "money_conserved": money_ok, "stock_conserved": stock_ok, "reserved_matches": reserved_ok,
        "ok": bool(money_ok and stock_ok and reserved_ok and inflight == 0),
    }
