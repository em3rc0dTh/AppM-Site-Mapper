ALTER TABLE telemetry_guardian_runtime_state
  ADD COLUMN IF NOT EXISTS manual_pause BOOLEAN NOT NULL DEFAULT FALSE,
  ADD COLUMN IF NOT EXISTS manual_pause_actor TEXT,
  ADD COLUMN IF NOT EXISTS manual_pause_at TIMESTAMPTZ;

CREATE TABLE IF NOT EXISTS telemetry_guardian_admin_events (
  admin_event_id UUID PRIMARY KEY,
  storage_domain TEXT NOT NULL,
  action TEXT NOT NULL,
  actor TEXT NOT NULL,
  reason TEXT NOT NULL,
  before_state JSONB,
  after_state JSONB,
  created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS telemetry_guardian_admin_events_recent_idx
  ON telemetry_guardian_admin_events (storage_domain, created_at DESC);

COMMENT ON TABLE telemetry_guardian_admin_events IS
  'Permanent P6 operator-control audit. Manual controls never bypass semantic retirement gates.';
