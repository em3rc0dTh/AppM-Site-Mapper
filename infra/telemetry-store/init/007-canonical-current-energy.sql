-- P1/P2 durable operational truth.
-- Ordinary PostgreSQL tables intentionally stay outside Timescale retention.
-- CANONICAL RAW may be retired later; these tables must survive independently.

CREATE TABLE IF NOT EXISTS telemetry_energy_state (
  energy_identity_id TEXT PRIMARY KEY,
  baseline_status TEXT NOT NULL
    CHECK (baseline_status IN ('NEW','BASELINE_PENDING','CERTIFIED','RECONCILIATION_REQUIRED')),
  epoch_id TEXT NOT NULL DEFAULT 'EPOCH-0001',
  authority_version TEXT NOT NULL DEFAULT 'SITE_MAPPER_VI_V1',
  source_identity TEXT,
  last_event_key TEXT,
  last_integration_at TIMESTAMPTZ,
  last_observed_at TIMESTAMPTZ,
  last_received_at TIMESTAMPTZ,
  last_power_w DOUBLE PRECISION,
  energy_lifetime_kwh DOUBLE PRECISION
    CHECK (energy_lifetime_kwh IS NULL OR energy_lifetime_kwh >= 0),
  pending_energy_kwh DOUBLE PRECISION NOT NULL DEFAULT 0
    CHECK (pending_energy_kwh >= 0),
  covered_seconds DOUBLE PRECISION NOT NULL DEFAULT 0
    CHECK (covered_seconds >= 0),
  integrated_intervals BIGINT NOT NULL DEFAULT 0
    CHECK (integrated_intervals >= 0),
  gap_intervals BIGINT NOT NULL DEFAULT 0
    CHECK (gap_intervals >= 0),
  quality TEXT NOT NULL DEFAULT 'PARTIAL',
  calibration_version TEXT,
  updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS telemetry_energy_state_source_idx
  ON telemetry_energy_state (source_identity);

CREATE TABLE IF NOT EXISTS telemetry_energy_events (
  energy_identity_id TEXT NOT NULL,
  event_key TEXT NOT NULL,
  payload_hash TEXT NOT NULL,
  source_identity TEXT NOT NULL,
  integration_at TIMESTAMPTZ NOT NULL,
  observed_at TIMESTAMPTZ NOT NULL,
  received_at TIMESTAMPTZ NOT NULL,
  power_w DOUBLE PRECISION,
  energy_delta_kwh DOUBLE PRECISION
    CHECK (energy_delta_kwh IS NULL OR energy_delta_kwh >= 0),
  disposition TEXT NOT NULL
    CHECK (disposition IN (
      'FIRST_ANCHOR',
      'INTEGRATED',
      'VALID_ZERO',
      'GAP_REANCHOR',
      'CALIBRATION_BOUNDARY',
      'SOURCE_BOUNDARY',
      'OUT_OF_ORDER',
      'INVALID_ANCHOR',
      'RECONCILIATION_PENDING'
    )),
  calibration_version TEXT,
  created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
  PRIMARY KEY (energy_identity_id, event_key)
);

CREATE INDEX IF NOT EXISTS telemetry_energy_events_time_idx
  ON telemetry_energy_events (energy_identity_id, integration_at DESC);

CREATE TABLE IF NOT EXISTS telemetry_current_state (
  target_id TEXT NOT NULL,
  target_type TEXT NOT NULL
    CHECK (target_type IN ('DEVICE','EQUIPMENT','ACCESS_PORT')),
  source_identity TEXT NOT NULL,
  binding_id TEXT NOT NULL,
  received_at TIMESTAMPTZ NOT NULL,
  sample JSONB NOT NULL,
  updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
  PRIMARY KEY (target_id, target_type, source_identity, binding_id)
);

CREATE INDEX IF NOT EXISTS telemetry_current_state_target_idx
  ON telemetry_current_state (target_id, target_type, received_at DESC);

COMMENT ON TABLE telemetry_energy_state IS
  'P1 durable canonical lifetime state; never subject to RAW retention.';
COMMENT ON TABLE telemetry_energy_events IS
  'P1 idempotency/transition evidence for canonical energy progression.';
COMMENT ON TABLE telemetry_current_state IS
  'P2 durable current operational state; independent from historical RAW retention.';
