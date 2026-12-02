-- P3 permanent historical rollups and richer P1 interval evidence.

ALTER TABLE telemetry_energy_events
  ADD COLUMN IF NOT EXISTS interval_start_at TIMESTAMPTZ,
  ADD COLUMN IF NOT EXISTS interval_start_power_w DOUBLE PRECISION,
  ADD COLUMN IF NOT EXISTS lifetime_before_kwh DOUBLE PRECISION,
  ADD COLUMN IF NOT EXISTS lifetime_after_kwh DOUBLE PRECISION,
  ADD COLUMN IF NOT EXISTS epoch_id TEXT,
  ADD COLUMN IF NOT EXISTS authority_version TEXT,
  ADD COLUMN IF NOT EXISTS provenance JSONB;

CREATE TABLE IF NOT EXISTS telemetry_rollup_hourly (
  bucket_start TIMESTAMPTZ NOT NULL,
  bucket_end TIMESTAMPTZ NOT NULL,
  energy_identity_id TEXT NOT NULL,
  provenance_key TEXT NOT NULL,
  source_identity TEXT NOT NULL,
  device_id TEXT,
  shelf_id TEXT,
  frame_id TEXT,
  panel_id TEXT,
  raw_point_id TEXT,
  calibration_version TEXT,
  authority_version TEXT NOT NULL,
  epoch_id TEXT NOT NULL,
  voltage_stats JSONB,
  current_stats JSONB,
  power_stats JSONB,
  energy_stats JSONB,
  observation_count BIGINT NOT NULL DEFAULT 0,
  quality_counts JSONB NOT NULL DEFAULT '{}'::jsonb,
  schema_version INTEGER NOT NULL DEFAULT 1,
  revision INTEGER NOT NULL DEFAULT 1,
  lifecycle TEXT NOT NULL DEFAULT 'OPEN'
    CHECK (lifecycle IN ('OPEN','FINALIZED','VERIFIED','FROZEN')),
  source_watermark_at TIMESTAMPTZ,
  finalized_at TIMESTAMPTZ,
  verified_at TIMESTAMPTZ,
  frozen_at TIMESTAMPTZ,
  created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
  updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
  PRIMARY KEY (bucket_start, energy_identity_id, provenance_key)
);

CREATE INDEX IF NOT EXISTS telemetry_rollup_hourly_identity_time_idx
  ON telemetry_rollup_hourly (energy_identity_id, bucket_start);
CREATE INDEX IF NOT EXISTS telemetry_rollup_hourly_parent_time_idx
  ON telemetry_rollup_hourly (panel_id, bucket_start);

CREATE TABLE IF NOT EXISTS telemetry_rollup_daily (
  bucket_start TIMESTAMPTZ NOT NULL,
  bucket_end TIMESTAMPTZ NOT NULL,
  energy_identity_id TEXT NOT NULL,
  provenance_key TEXT NOT NULL,
  source_identity TEXT NOT NULL,
  device_id TEXT,
  shelf_id TEXT,
  frame_id TEXT,
  panel_id TEXT,
  raw_point_id TEXT,
  calibration_version TEXT,
  authority_version TEXT NOT NULL,
  epoch_id TEXT NOT NULL,
  voltage_stats JSONB,
  current_stats JSONB,
  power_stats JSONB,
  energy_stats JSONB,
  observation_count BIGINT NOT NULL DEFAULT 0,
  quality_counts JSONB NOT NULL DEFAULT '{}'::jsonb,
  schema_version INTEGER NOT NULL DEFAULT 1,
  revision INTEGER NOT NULL DEFAULT 1,
  lifecycle TEXT NOT NULL DEFAULT 'OPEN'
    CHECK (lifecycle IN ('OPEN','FINALIZED','VERIFIED','FROZEN')),
  source_watermark_at TIMESTAMPTZ,
  finalized_at TIMESTAMPTZ,
  verified_at TIMESTAMPTZ,
  frozen_at TIMESTAMPTZ,
  created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
  updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
  PRIMARY KEY (bucket_start, energy_identity_id, provenance_key)
);

CREATE INDEX IF NOT EXISTS telemetry_rollup_daily_identity_time_idx
  ON telemetry_rollup_daily (energy_identity_id, bucket_start);

CREATE TABLE IF NOT EXISTS telemetry_rollup_monthly (
  bucket_start TIMESTAMPTZ NOT NULL,
  bucket_end TIMESTAMPTZ NOT NULL,
  energy_identity_id TEXT NOT NULL,
  provenance_key TEXT NOT NULL,
  source_identity TEXT NOT NULL,
  device_id TEXT,
  shelf_id TEXT,
  frame_id TEXT,
  panel_id TEXT,
  raw_point_id TEXT,
  calibration_version TEXT,
  authority_version TEXT NOT NULL,
  epoch_id TEXT NOT NULL,
  voltage_stats JSONB,
  current_stats JSONB,
  power_stats JSONB,
  energy_stats JSONB,
  observation_count BIGINT NOT NULL DEFAULT 0,
  quality_counts JSONB NOT NULL DEFAULT '{}'::jsonb,
  schema_version INTEGER NOT NULL DEFAULT 1,
  revision INTEGER NOT NULL DEFAULT 1,
  lifecycle TEXT NOT NULL DEFAULT 'OPEN'
    CHECK (lifecycle IN ('OPEN','FINALIZED','VERIFIED','FROZEN')),
  source_watermark_at TIMESTAMPTZ,
  finalized_at TIMESTAMPTZ,
  verified_at TIMESTAMPTZ,
  frozen_at TIMESTAMPTZ,
  created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
  updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
  PRIMARY KEY (bucket_start, energy_identity_id, provenance_key)
);

CREATE INDEX IF NOT EXISTS telemetry_rollup_monthly_identity_time_idx
  ON telemetry_rollup_monthly (energy_identity_id, bucket_start);

CREATE TABLE IF NOT EXISTS telemetry_history_coverage (
  dataset TEXT NOT NULL,
  resolution TEXT NOT NULL
    CHECK (resolution IN ('RAW','HOURLY','DAILY','MONTHLY')),
  range_start TIMESTAMPTZ NOT NULL,
  range_end TIMESTAMPTZ NOT NULL,
  lifecycle TEXT NOT NULL
    CHECK (lifecycle IN ('OPEN','FINALIZED','VERIFIED','FROZEN','RAW_DROPPED','GAP')),
  revision INTEGER NOT NULL DEFAULT 1,
  metadata JSONB NOT NULL DEFAULT '{}'::jsonb,
  updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
  PRIMARY KEY (dataset, resolution, range_start, range_end)
);

COMMENT ON TABLE telemetry_rollup_hourly IS
  'P3 minimum permanent historical replacement for CANONICAL RAW.';
COMMENT ON TABLE telemetry_history_coverage IS
  'P4/P8 explicit tier/lifecycle coverage map; never inferred by blind table scans.';
