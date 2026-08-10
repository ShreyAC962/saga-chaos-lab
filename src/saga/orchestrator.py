"""Saga orchestrator.

Forward path: reserve payment (debit account), reserve inventory, confirm order.
Any step failure triggers compensation of all completed steps in reverse.

Two properties make this crash-safe:

1. Each step's forward action AND its saga_steps log row commit in ONE database
   transaction. There is no state where money moved but the step is unlogged, or
   logged but not applied. The UNIQUE(saga_id, step, status) constraint makes
   replay idempotent: re-running a done step is a no-op.

2. Recovery is a pure function of the log. On restart, resume() reads a saga's
   steps and either drives it forward (if it can complete) or compensates every
   done step (if it was mid-flight), always reaching a consistent terminal state.

Crash injection: SAGA_CRASH_STEP + SAGA_CRASH_PHASE hard-kill the process
(os._exit) before or after a chosen step's commit, so the chaos harness can hit
every boundary.
"""

from __future__ import annotations

import json
import os
import uuid

import asyncpg

from .config import Settings
from .logging_config import get_logger

_log = get_logger("orchestrator")


class StepFailure(Exception):
    """A business failure (e.g. insufficient funds) that triggers compensation."""


def _maybe_crash(settings: Settings, step: str, phase: str) -> None:
    if settings.crash_step == step and settings.crash_phase == phase:
        _log.warning("chaos_crash", step=step, phase=phase)
        os._exit(137)


class Orchestrator:
    def __init__(self, pool: asyncpg.Pool, settings: Settings) -> None:
        self._pool = pool
        self._settings = settings

    async def _step(self, saga_id, step, forward_sql_args, payload) -> None:
        """Execute one forward step: apply the action and log it, atomically."""
        _maybe_crash(self._settings, step, "before_commit")
        async with self._pool.acquire() as conn:
            async with conn.transaction():
                logged = await conn.fetchval(
                    "INSERT INTO saga_steps (saga_id, step, status, payload) "
                    "VALUES ($1, $2, 'done', $3::jsonb) "
                    "ON CONFLICT (saga_id, step, status) DO NOTHING RETURNING id",
                    saga_id, step, json.dumps(payload))
                if logged is None:
                    return  # already done (idempotent replay)
                sql, args, guard = forward_sql_args
                affected = await conn.execute(sql, *args)
                if guard and affected.endswith(" 0"):
                    raise StepFailure(f"{step} guard failed")
        _maybe_crash(self._settings, step, "after_commit")

    async def run(self, order_id: str, account: str, amount: int, sku: str, qty: int) -> uuid.UUID:
        saga_id = uuid.uuid4()
        async with self._pool.acquire() as conn:
            await conn.execute(
                "INSERT INTO sagas (id, order_id, amount_cents, sku, qty) VALUES ($1,$2,$3,$4,$5)",
                saga_id, order_id, amount, sku, qty)
        try:
            await self._step(saga_id, "payment",
                             ("UPDATE accounts SET balance = balance - $1 WHERE id=$2 AND balance >= $1",
                              (amount, account), True), {"account": account, "amount": amount})
            await self._step(saga_id, "inventory",
                             ("UPDATE inventory SET available = available - $1, reserved = reserved + $1 "
                              "WHERE sku=$2 AND available >= $1", (qty, sku), True), {"sku": sku, "qty": qty})
            await self._step(saga_id, "confirm",
                             ("UPDATE sagas SET state='completed' WHERE id=$1", (saga_id,), False), {})
        except StepFailure as exc:
            _log.info("step_failed_compensating", saga=str(saga_id), error=str(exc))
            await self.compensate(saga_id)
            raise
        return saga_id

    async def compensate(self, saga_id: uuid.UUID) -> None:
        """Undo every done step in reverse. Idempotent via the compensated log row."""
        async with self._pool.acquire() as conn:
            saga = await conn.fetchrow("SELECT * FROM sagas WHERE id=$1", saga_id)
            done = {r["step"] for r in await conn.fetch(
                "SELECT step FROM saga_steps WHERE saga_id=$1 AND status='done'", saga_id)}
            compensated = {r["step"] for r in await conn.fetch(
                "SELECT step FROM saga_steps WHERE saga_id=$1 AND status='compensated'", saga_id)}

        for step in ("inventory", "payment"):  # reverse order
            if step in done and step not in compensated:
                await self._compensate_step(saga_id, step, saga)
        async with self._pool.acquire() as conn:
            await conn.execute("UPDATE sagas SET state='compensated' WHERE id=$1 AND state<>'completed'", saga_id)  # noqa: E501

    async def _compensate_step(self, saga_id, step, saga) -> None:
        async with self._pool.acquire() as conn:
            async with conn.transaction():
                marked = await conn.fetchval(
                    "INSERT INTO saga_steps (saga_id, step, status) VALUES ($1,$2,'compensated') "
                    "ON CONFLICT (saga_id, step, status) DO NOTHING RETURNING id", saga_id, step)
                if marked is None:
                    return
                if step == "payment":
                    await conn.execute("UPDATE accounts SET balance = balance + $1 WHERE id=$2",
                                       saga["amount_cents"], (await self._account(saga_id)))
                elif step == "inventory":
                    await conn.execute(
                        "UPDATE inventory SET available = available + $1, reserved = reserved - $1 WHERE sku=$2",  # noqa: E501
                        saga["qty"], saga["sku"])

    async def _account(self, saga_id) -> str:
        async with self._pool.acquire() as conn:
            row = await conn.fetchrow(
                "SELECT payload->>'account' AS a FROM saga_steps WHERE saga_id=$1 AND step='payment' LIMIT 1",
                saga_id)
        return row["a"]

    async def resume(self, saga_id: uuid.UUID) -> str:
        """Recovery: drive a mid-flight saga to a terminal state from its log."""
        async with self._pool.acquire() as conn:
            saga = await conn.fetchrow("SELECT * FROM sagas WHERE id=$1", saga_id)
            if saga["state"] in ("completed", "compensated"):
                return saga["state"]
            done = {r["step"] for r in await conn.fetch(
                "SELECT step FROM saga_steps WHERE saga_id=$1 AND status='done'", saga_id)}
        # A partial saga that has not confirmed is rolled back. (Policy: forward
        # recovery only after all reservations succeeded; otherwise compensate.)
        if "confirm" in done:
            async with self._pool.acquire() as conn:
                await conn.execute("UPDATE sagas SET state='completed' WHERE id=$1", saga_id)
            return "completed"
        await self.compensate(saga_id)
        return "compensated"
