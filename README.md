# saga-chaos-lab

**A three-service orchestrated saga (payment, inventory, order) whose point is the chaos harness: it kills the process at every step boundary, runs recovery, and proves the saga always reaches a consistent terminal state. Seven crash points, seven consistent recoveries, every cell linked to its executed run.**

![CI](https://img.shields.io/badge/ci-ruff%20%2B%20pytest%20%2B%20kill%20matrix-blue)
![Coverage](https://img.shields.io/badge/coverage-91%25%20measured-brightgreen)
![License](https://img.shields.io/badge/license-MIT-lightgrey)
![Matrix](https://img.shields.io/badge/kill%20matrix-7%2F7%20consistent%20(measured)-informational)

## What this solves

- Distributed transactions have no rollback, so a crash mid-saga can leave money debited with no order, or stock reserved with no payment; this harness kills at every boundary and proves the saga recovers to full consistency each time.
- "Compensation logic" is usually asserted, never tested against real process death; here recovery is exercised by an actual `os._exit` at each step and verified by a money-and-stock conservation oracle.
- Concurrent recovery (two workers resuming the same crashed saga) is where naive compensation double-refunds; this one is idempotent by construction and tested for it.

## Why this exists

The saga pattern is the standard answer to "I need a transaction across services that do not share a database", and it is deceptively easy to get 90 percent right: the happy path works, the obvious failure (insufficient funds) compensates, and it ships. The other 10 percent is where the money goes missing: the process dies after debiting the account but before reserving stock, or after reserving stock but before confirming the order, or a recovery worker runs twice. These are not edge cases in production; they are Tuesday.

This repo treats those boundaries as the actual specification. An orchestrator (ADR-001) drives three steps: reserve payment (debit account), reserve inventory, confirm order. Every step's forward action and its append-only log row commit in a single database transaction (ADR-002), so the log is ground truth: if a step is logged done, its effect happened, full stop. Recovery is then a pure function of the log, `resume()` reads a crashed saga's steps and either drives it forward (if confirm already committed) or compensates every done step in reverse. The chaos harness (`chaos/kill_matrix.py`) spawns a real subprocess that hard-crashes at a chosen `(step, phase)`, then runs recovery and checks a conservation oracle: money in plus money spent equals the starting balance, reserved stock plus available equals the starting stock, and no saga is left in-flight.

The result is the failure-point matrix below: seven crash points, all consistent, each backed by a committed run.

## The kill matrix

![Kill matrix](docs/images/kill_matrix.png)

![State machine](docs/images/state_machine.png)

Note the one asymmetric row: crashing at `confirm/after_commit` recovers *forward* to `completed`, because the confirm step's commit is in the log; every earlier crash compensates back to full restoration. Recovery direction is decided by the log, not by where the crash happened.

## Tech stack

| Technology | Role in this project | Why chosen here |
|---|---|---|
| Python 3.11 asyncio | Orchestrator, harness | Separate OS processes so `os._exit` is a real crash, not a caught exception |
| PostgreSQL 16 | Saga log, service state | Atomic step+log commit is the whole crash-safety argument; UNIQUE constraints make replay and compensation idempotent |
| Append-only step log | Ground truth for recovery | `resume()` is a pure function of it; no reconciling log against reality |
| Subprocess crash injection | The proof | A real process death at each boundary, supervised and recovered |
| Conservation oracle | Pass/fail per cell | Money and stock accounted for globally, not just per-saga status |
| pytest + pytest-cov | Suite | 6 tests incl. idempotent and concurrent recovery; 91 percent measured |
| GitHub Actions | CI | Lint, tests, and the kill matrix as a gating step on every push |

## Quickstart

Prerequisites: Python 3.11+, Docker (Postgres), git.

```bash
git clone https://github.com/<you>/saga-chaos-lab.git
cd saga-chaos-lab
docker run -d -p 5432:5432 -e POSTGRES_USER=ledger -e POSTGRES_PASSWORD=ledger -e POSTGRES_DB=saga postgres:16
python -m venv .venv && source .venv/bin/activate
pip install -e ".[dev]"

pytest --cov=saga            # test suite
python chaos/kill_matrix.py  # the headline: crash at every boundary, recover, verify
```

## The numbers

The kill matrix (`benchmark/results/kill_matrix.json`), all measured:

| Crash point | Worker died | Recovered to | Balance | Reserved | Consistent |
|---|---|---|---|---|---|
| no crash | no | completed | 995,000 | 3 | yes |
| payment / before_commit | yes | compensated | 1,000,000 | 0 | yes |
| payment / after_commit | yes | compensated | 1,000,000 | 0 | yes |
| inventory / before_commit | yes | compensated | 1,000,000 | 0 | yes |
| inventory / after_commit | yes | compensated | 1,000,000 | 0 | yes |
| confirm / before_commit | yes | compensated | 1,000,000 | 0 | yes |
| confirm / after_commit | yes | completed | 995,000 | 3 | yes |

Seven of seven consistent. Every compensated row restores the starting balance and zero reserved stock; the two completed rows debit exactly one order.

## Architecture decisions

[ADR-001](docs/adr/001-orchestration-over-choreography.md): orchestration over choreography, chosen for the centralized recovery decision the chaos matrix needs. [ADR-002](docs/adr/002-atomic-step-and-log.md): each step's action and its log row commit in one transaction, which is what lets recovery trust the log absolutely.

## Intentionally out of scope

- Cross-service physical isolation. All three services share one database here so the demo runs locally; the atomic step+log guarantee then holds trivially. Production splits stores per service and moves each step's log local to its service (see below).
- Timeouts and retries on step RPCs. The failure modeled is crash, not slowness; a real deployment adds per-step timeouts that trigger the same compensation path.
- A pivot step that itself fans out. Kept to a linear three-step saga so the matrix is legible; the log-based recovery generalizes to branches.

## Security and compliance

Amounts are integer cents; the account and inventory are the only mutable state and both are re-derivable from the saga log. No external calls, no secrets beyond the DSN. The saga log is append-only and auditable: every saga's full history of done and compensated steps is queryable.

## Failure modes

| Failure | Detection | Behaviour | Recovery |
|---|---|---|---|
| Crash before any step commits | Saga stuck in 'started' | resume() sees no done steps, compensates to no-op | Consistent; matrix row 1-2 |
| Crash after a debit, before next step | Log shows payment done only | resume() compensates payment | Balance restored; tested |
| Crash after confirm commits | Log shows confirm done | resume() drives forward to completed | Order stands; matrix last row |
| Two recovery workers race | Both call resume() | Compensated-marker UNIQUE serializes them; each undo happens once | Idempotent; tested at 4-way |
| Postgres down mid-step | Transaction rolls back | Neither effect nor log row commits; step simply did not happen | Clean retry; the atomicity guarantee |
| Business failure (no stock) | Step guard returns 0 rows | StepFailure triggers in-line compensation | Compensated; tested |

## Hardest problem solved

The subtle correctness question in a saga is not the happy path or even single-crash recovery; it is recovery running more than once. In production, recovery is triggered by a supervisor, a health check, and an operator all noticing the same stuck saga, and they can fire concurrently. If compensation is not idempotent, two recovery workers each refund the payment and the account ends up over-credited, a bug that turns a crash into a financial loss in the opposite direction.

I built the answer into the log rather than bolting on a lock. Compensation inserts a `(saga_id, step, 'compensated')` marker and performs the undo in the same transaction, and that marker has a UNIQUE constraint. Two concurrent compensations of the same step both attempt the insert; Postgres serializes them, one wins and does the undo, the other's insert conflicts (`ON CONFLICT DO NOTHING` returns nothing) and it returns without touching balances. The test fires four concurrent `resume()` calls at one crashed saga and asserts the balance is restored exactly once and the oracle passes. The generalization I take from it: idempotency of a distributed side effect should live in the same transactional record that authorizes the effect, not in an external lock that can itself fail, which is the same lesson the transactional-outbox and idempotency-shield projects arrive at from different directions.

## Future work

- Split the three services into separate stores with per-service step logs, and an orchestrator that talks to them over RPC (the honest production shape; ADR-002 notes the gap it closes).
- Per-step timeouts feeding the same compensation path, to cover slow rather than dead steps.
- A saga dashboard over the log (in-flight, completed, compensated, oldest-open).
- Property-based testing that generates random crash sequences, not just the fixed matrix.
- First metric to watch in production: count and age of sagas in 'started'. A growing backlog means recovery is not keeping up, long before any inconsistency surfaces.

## License

MIT
