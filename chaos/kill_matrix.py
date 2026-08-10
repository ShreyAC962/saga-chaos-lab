"""Chaos matrix: kill the saga at every (step, phase) boundary, then run recovery
and assert the invariants hold. Produces the failure-point matrix the README
shows: every cell must reach a consistent terminal state.

For each of the crash points {payment, inventory, confirm} x {before_commit,
after_commit}, plus a no-crash baseline: seed fresh state, spawn a worker that
hard-crashes at that point, resume the saga from its log, and verify money and
stock are conserved with no saga left in-flight.
"""

from __future__ import annotations

import asyncio
import json
import os
import pathlib
import subprocess
import sys
import uuid

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent / "src"))

from saga.config import Settings  # noqa: E402
from saga.db import apply_schema, create_pool, invariants, seed  # noqa: E402
from saga.orchestrator import Orchestrator  # noqa: E402

START_BAL = 1_000_000
START_STOCK = 1000
STEPS = ["payment", "inventory", "confirm"]
PHASES = ["before_commit", "after_commit"]


async def one_cell(pool, settings, crash_step, crash_phase) -> dict:
    await seed(pool, START_BAL, START_STOCK)
    saga_id = str(uuid.uuid4())
    env = {**os.environ,
           "PYTHONPATH": str(pathlib.Path(__file__).resolve().parent.parent / "src"),
           "SAGA_CRASH_STEP": crash_step or "", "SAGA_CRASH_PHASE": crash_phase or ""}
    proc = subprocess.run(
        [sys.executable, "-m", "run_worker", saga_id, "acct-1", "5000", "SKU-1", "3"],
        cwd=str(pathlib.Path(__file__).resolve().parent), env=env,
        capture_output=True, text=True)
    crashed = proc.returncode != 0
    # recovery: resume from the log
    orch = Orchestrator(pool, Settings(_env_file=None))
    terminal = await orch.resume(uuid.UUID(saga_id))
    inv = await invariants(pool, START_BAL, START_STOCK)
    return {
        "crash_step": crash_step or "none", "crash_phase": crash_phase or "none",
        "worker_crashed": crashed, "recovered_to": terminal,
        "invariants_ok": inv["ok"], "balance": inv["balance"],
        "reserved": inv["reserved"], "inflight": inv["inflight"],
    }


async def main() -> None:
    settings = Settings(_env_file=None)
    pool = await create_pool(settings)
    await apply_schema(pool)
    cells = [(None, None)] + [(s, p) for s in STEPS for p in PHASES]
    results = []
    for step, phase in cells:
        res = await one_cell(pool, settings, step, phase)
        results.append(res)
        flag = "OK" if res["invariants_ok"] else "FAIL"
        print(f"[{flag}] crash={res['crash_step']}/{res['crash_phase']:>13} -> {res['recovered_to']:>11} "
              f"balance={res['balance']} reserved={res['reserved']} inflight={res['inflight']}")
    await pool.close()
    out = pathlib.Path("benchmark/results/kill_matrix.json")
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(results, indent=2))
    all_ok = all(r["invariants_ok"] for r in results)
    print(f"\nAll {len(results)} cells consistent: {all_ok}")
    sys.exit(0 if all_ok else 1)


if __name__ == "__main__":
    asyncio.run(main())
