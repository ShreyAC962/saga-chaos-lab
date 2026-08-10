"""Child worker: runs one saga with a configured crash point, then exits.
Invoked by the harness as a subprocess so os._exit is a real process death."""

from __future__ import annotations

import asyncio
import sys

from saga.config import Settings
from saga.db import create_pool
from saga.orchestrator import Orchestrator, StepFailure


async def main() -> None:
    saga_id = sys.argv[1]
    account, amount, sku, qty = sys.argv[2], int(sys.argv[3]), sys.argv[4], int(sys.argv[5])
    settings = Settings()  # reads SAGA_CRASH_STEP / SAGA_CRASH_PHASE from env
    pool = await create_pool(settings)
    orch = Orchestrator(pool, settings)
    try:
        # deterministic saga id so the harness can resume it
        import uuid
        orch_saga = uuid.UUID(saga_id)
        async with pool.acquire() as conn:
            await conn.execute(
                "INSERT INTO sagas (id, order_id, amount_cents, sku, qty) VALUES ($1,$2,$3,$4,$5) "
                "ON CONFLICT DO NOTHING", orch_saga, saga_id, amount, sku, qty)
        await _run_with_id(orch, orch_saga, account, amount, sku, qty)
    except StepFailure:
        pass
    finally:
        await pool.close()


async def _run_with_id(orch, saga_id, account, amount, sku, qty):
    await orch._step(saga_id, "payment",
                     ("UPDATE accounts SET balance = balance - $1 WHERE id=$2 AND balance >= $1",
                      (amount, account), True), {"account": account, "amount": amount})
    await orch._step(saga_id, "inventory",
                     ("UPDATE inventory SET available = available - $1, reserved = reserved + $1 "
                      "WHERE sku=$2 AND available >= $1", (qty, sku), True), {"sku": sku, "qty": qty})
    await orch._step(saga_id, "confirm",
                     ("UPDATE sagas SET state='completed' WHERE id=$1", (saga_id,), False), {})


if __name__ == "__main__":
    asyncio.run(main())
