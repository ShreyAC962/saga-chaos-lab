import uuid

import pytest

from saga.config import Settings
from saga.db import invariants
from saga.orchestrator import Orchestrator, StepFailure

S = Settings(_env_file=None)


async def test_happy_path_completes(pool):
    orch = Orchestrator(pool, S)
    await orch.run("o1", "acct-1", 5000, "SKU-1", 3)
    inv = await invariants(pool, 1_000_000, 1000)
    assert inv["completed"] == 1 and inv["balance"] == 995000 and inv["reserved"] == 3 and inv["ok"]


async def test_insufficient_stock_compensates_payment(pool):
    orch = Orchestrator(pool, S)
    with pytest.raises(StepFailure):
        await orch.run("o2", "acct-1", 5000, "SKU-1", 99999)
    inv = await invariants(pool, 1_000_000, 1000)
    assert inv["balance"] == 1_000_000 and inv["reserved"] == 0 and inv["ok"]


async def test_insufficient_funds_fails_first_step(pool):
    orch = Orchestrator(pool, S)
    with pytest.raises(StepFailure):
        await orch.run("o3", "acct-1", 9_999_999, "SKU-1", 1)
    inv = await invariants(pool, 1_000_000, 1000)
    assert inv["balance"] == 1_000_000 and inv["reserved"] == 0 and inv["ok"]


async def test_compensation_is_idempotent(pool):
    orch = Orchestrator(pool, S)
    sid = uuid.uuid4()
    async with pool.acquire() as c:
        await c.execute("INSERT INTO sagas (id,order_id,amount_cents,sku,qty) VALUES ($1,'o',5000,'SKU-1',3)", sid)
    await orch._step(sid, "payment",
                     ("UPDATE accounts SET balance = balance - $1 WHERE id=$2 AND balance >= $1",
                      (5000, "acct-1"), True), {"account": "acct-1", "amount": 5000})
    await orch.compensate(sid)
    await orch.compensate(sid)  # second compensation must be a no-op
    await orch.compensate(sid)
    inv = await invariants(pool, 1_000_000, 1000)
    assert inv["balance"] == 1_000_000  # refunded exactly once, not thrice


@pytest.mark.asyncio
async def test_concurrent_recovery_refunds_once(pool):
    """War-story property: two recovery workers resuming the same crashed saga
    must not double-refund. The compensated-marker row makes it idempotent."""
    import asyncio
    orch = Orchestrator(pool, S)
    sid = uuid.uuid4()
    async with pool.acquire() as c:
        await c.execute("INSERT INTO sagas (id,order_id,amount_cents,sku,qty) VALUES ($1,'o',5000,'SKU-1',3)", sid)
    for step, sql, args in [
        ("payment", "UPDATE accounts SET balance = balance - $1 WHERE id=$2 AND balance >= $1", (5000, "acct-1")),
        ("inventory", "UPDATE inventory SET available = available - $1, reserved = reserved + $1 WHERE sku=$2 AND available >= $1", (3, "SKU-1")),
    ]:
        payload = {"account": "acct-1", "amount": 5000} if step == "payment" else {"sku": "SKU-1", "qty": 3}
        await orch._step(sid, step, (sql, args, True), payload)
    # two concurrent resumes race
    await asyncio.gather(*[Orchestrator(pool, S).resume(sid) for _ in range(4)])
    inv = await invariants(pool, 1_000_000, 1000)
    assert inv["balance"] == 1_000_000 and inv["reserved"] == 0 and inv["ok"]


async def test_forward_recovery_when_confirm_committed(pool):
    """A saga whose confirm step committed before a crash recovers forward."""
    orch = Orchestrator(pool, S)
    sid = uuid.uuid4()
    async with pool.acquire() as c:
        await c.execute("INSERT INTO sagas (id,order_id,amount_cents,sku,qty) VALUES ($1,'o',5000,'SKU-1',3)", sid)
    for step, sql, args, payload in [
        ("payment", "UPDATE accounts SET balance = balance - $1 WHERE id=$2 AND balance >= $1", (5000, "acct-1"), {"account": "acct-1", "amount": 5000}),
        ("inventory", "UPDATE inventory SET available = available - $1, reserved = reserved + $1 WHERE sku=$2 AND available >= $1", (3, "SKU-1"), {"sku": "SKU-1", "qty": 3}),
        ("confirm", "UPDATE sagas SET state='completed' WHERE id=$1", (sid,), {}),
    ]:
        await orch._step(sid, step, (sql, args, step != "confirm"), payload)
    assert await orch.resume(sid) == "completed"
    inv = await invariants(pool, 1_000_000, 1000)
    assert inv["completed"] == 1 and inv["ok"]
