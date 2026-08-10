# ADR-001: Orchestrated saga over choreography

## Context

A saga coordinating payment, inventory, and order confirmation can be driven by
a central orchestrator or by services reacting to each other's events
(choreography).

## Options considered

1. Choreography: each service emits events, others react. No central component,
   but the saga's state is smeared across services and event logs, so "why is
   this order stuck" has no single answer, and compensation ordering is emergent.
2. Orchestration: one component owns the saga state machine, calls each step,
   and drives compensation in reverse on failure.

## Decision

Orchestration. The recovery story is the reason: a crashed saga must reach a
consistent terminal state, and that requires a single authority that can read
the saga's progress and decide forward-or-compensate. Here that authority is the
append-only step log; resume() is a pure function of it. Choreography can be made
correct but distributes the recovery decision, which is exactly the thing the
chaos matrix needs to verify centrally.

## Consequences

- Positive: one place to inspect and recover saga state; the kill matrix can
  assert a terminal state per crash point because there is one recovery path.
- Negative: the orchestrator is a component to run and scale; it is stateless
  over the log, so it scales horizontally, and concurrent recovery is safe
  (idempotent compensation, tested).
