# ADR-002: Each step's action and its log row commit in one transaction

## Context

Crash safety hinges on never having a state where a step's effect happened but
was not recorded, or was recorded but did not happen. That is the same
dual-write problem the outbox pattern solves, applied to saga steps.

## Options considered

1. Apply the effect, then log it (two writes): a crash between them leaves the
   log lying in one direction or the other, and recovery cannot trust it.
2. Log intent, apply, log done (three writes): more states, same class of gap.
3. One transaction: the forward action and the 'done' log row commit together,
   with UNIQUE(saga_id, step, status) making replay a no-op.

## Decision

Option 3, the boring and correct one. Because the effect and its record are
atomic, the log is ground truth: if a step is logged done, its effect happened,
full stop. Recovery reads the log and never has to reconcile it against reality.
Compensation mirrors this: the 'compensated' marker and the undo action commit
together, so concurrent recovery workers cannot double-undo (the marker's UNIQUE
constraint serializes them).

## Consequences

- Positive: the whole recovery argument reduces to "trust the log", which the
  kill matrix and the concurrent-recovery test validate.
- Negative: it requires the step's effect to live in a transactional store the
  orchestrator can write in the same transaction as the log. Cross-service steps
  (effect in service A's DB, log in the orchestrator's DB) reintroduce the gap;
  the production answer is each service owning its step log locally, which the
  README's scaling section describes.
