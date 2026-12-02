CREATE TABLE IF NOT EXISTS telemetry_capacity_measurement_runs (
  measurement_run_id UUID PRIMARY KEY,
  storage_domain TEXT NOT NULL,
  measurement_class TEXT NOT NULL
    CHECK (measurement_class IN ('STEADY','EXTENDED','BURST')),
  status TEXT NOT NULL
    CHECK (status IN ('RUNNING','COMPLETED','FAILED')),
  source_profile JSONB NOT NULL,
  start_snapshot JSONB NOT NULL,
  end_snapshot JSONB,
  derived JSONB NOT NULL DEFAULT '{}'::jsonb,
  started_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
  completed_at TIMESTAMPTZ,
  updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE UNIQUE INDEX IF NOT EXISTS telemetry_capacity_one_running_class_idx
  ON telemetry_capacity_measurement_runs (storage_domain, measurement_class)
  WHERE status='RUNNING';

CREATE TABLE IF NOT EXISTS telemetry_capacity_observations (
  observation_id UUID PRIMARY KEY,
  storage_domain TEXT NOT NULL,
  capacity_profile_id UUID REFERENCES telemetry_capacity_profiles(capacity_profile_id),
  snapshot JSONB NOT NULL,
  observed_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS telemetry_capacity_observations_recent_idx
  ON telemetry_capacity_observations (storage_domain, observed_at DESC);

ALTER TABLE telemetry_capacity_profiles
  ADD COLUMN IF NOT EXISTS calculation JSONB NOT NULL DEFAULT '{}'::jsonb,
  ADD COLUMN IF NOT EXISTS approval_ref TEXT;

COMMENT ON TABLE telemetry_capacity_measurement_runs IS
  'P10 measured STEADY/EXTENDED/BURST capacity evidence; no guessed bytes/row.';
