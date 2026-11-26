-- Shift-handover reassembly: one temporary position, claimable move steps,
-- idempotent confirmations and manually rechecked actual positions.

CREATE TABLE IF NOT EXISTS actual_placements (
    tower_code VARCHAR(16) NOT NULL REFERENCES towers(code),
    slot VARCHAR(8) NOT NULL,
    chime_serial VARCHAR(12) REFERENCES chimes(serial),
    updated_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    PRIMARY KEY (tower_code, slot)
);
CREATE INDEX IF NOT EXISTS actual_placements_tower_chime
    ON actual_placements(tower_code, chime_serial);

CREATE TABLE IF NOT EXISTS reassembly_orders (
    tower_code VARCHAR(16) PRIMARY KEY REFERENCES towers(code),
    plan_code VARCHAR(24) NOT NULL REFERENCES rack_plans(code),
    generation INTEGER NOT NULL DEFAULT 1,
    status VARCHAR(20) NOT NULL DEFAULT 'planning'
        CHECK (status IN ('planning','ready','active','report_actual','needs_replan','blocked','completed','stopped')),
    blocked_reason VARCHAR(300) NOT NULL DEFAULT '',
    recheck_note VARCHAR(200) NOT NULL DEFAULT '',
    idempotency_key VARCHAR(120) NOT NULL DEFAULT '',
    created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS reassembly_steps (
    id BIGSERIAL PRIMARY KEY,
    tower_code VARCHAR(16) NOT NULL REFERENCES towers(code),
    plan_code VARCHAR(24) NOT NULL REFERENCES rack_plans(code),
    generation INTEGER NOT NULL DEFAULT 1,
    step_no INTEGER NOT NULL,
    chime_serial VARCHAR(12) NOT NULL REFERENCES chimes(serial),
    from_slot VARCHAR(8) NOT NULL,
    to_slot VARCHAR(8) NOT NULL,
    group_signature VARCHAR(64) NOT NULL REFERENCES resonance_runs(signature),
    status VARCHAR(16) NOT NULL DEFAULT 'pending'
        CHECK (status IN ('pending','claimed','done','invalid','blocked','stopped')),
    invalid_reason VARCHAR(200) NOT NULL DEFAULT '',
    confirmation_note VARCHAR(200) NOT NULL DEFAULT '',
    idempotency_key VARCHAR(120) NOT NULL DEFAULT '',
    claim_token VARCHAR(64) NOT NULL DEFAULT '',
    created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    claimed_at TIMESTAMP,
    confirmed_at TIMESTAMP,
    UNIQUE (plan_code, generation, step_no)
);
CREATE INDEX IF NOT EXISTS reassembly_steps_tower_status ON reassembly_steps(tower_code, status, id);
CREATE INDEX IF NOT EXISTS reassembly_steps_plan ON reassembly_steps(plan_code, id);
CREATE UNIQUE INDEX IF NOT EXISTS one_claimed_reassembly_step
    ON reassembly_steps(tower_code) WHERE status = 'claimed';
CREATE UNIQUE INDEX IF NOT EXISTS reassembly_step_confirmation_key
    ON reassembly_steps(idempotency_key) WHERE idempotency_key <> '';

CREATE TABLE IF NOT EXISTS idempotent_requests (
    idempotency_key VARCHAR(120) PRIMARY KEY,
    request_scope VARCHAR(60) NOT NULL DEFAULT '',
    resource_id VARCHAR(80) NOT NULL DEFAULT '',
    response_json TEXT NOT NULL,
    status_code INTEGER NOT NULL DEFAULT 200,
    created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP
);
