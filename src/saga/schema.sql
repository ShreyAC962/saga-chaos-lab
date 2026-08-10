-- Saga state and the three services' data, all in one database so the demo runs
-- locally; in production each service owns its store and the orchestrator talks
-- to them over RPC. The saga log is the source of truth for recovery.

CREATE TABLE IF NOT EXISTS sagas (
    id           UUID PRIMARY KEY,
    order_id     TEXT NOT NULL,
    amount_cents BIGINT NOT NULL,
    sku          TEXT NOT NULL,
    qty          INT NOT NULL,
    state        TEXT NOT NULL DEFAULT 'started',  -- started|completed|compensated
    created_at   TIMESTAMPTZ NOT NULL DEFAULT now()
);

-- Append-only step log. Each step records its forward action and whether it has
-- been compensated. Recovery reads this to decide what to finish or undo.
CREATE TABLE IF NOT EXISTS saga_steps (
    id          BIGSERIAL PRIMARY KEY,
    saga_id     UUID NOT NULL REFERENCES sagas(id),
    step        TEXT NOT NULL,       -- payment | inventory | confirm
    status      TEXT NOT NULL,       -- done | compensated
    payload     JSONB NOT NULL DEFAULT '{}',
    created_at  TIMESTAMPTZ NOT NULL DEFAULT now(),
    UNIQUE (saga_id, step, status)   -- idempotent: a step is done/compensated once
);

-- Service state.
CREATE TABLE IF NOT EXISTS accounts (
    id TEXT PRIMARY KEY, balance BIGINT NOT NULL
);
CREATE TABLE IF NOT EXISTS inventory (
    sku TEXT PRIMARY KEY, available INT NOT NULL, reserved INT NOT NULL DEFAULT 0
);
