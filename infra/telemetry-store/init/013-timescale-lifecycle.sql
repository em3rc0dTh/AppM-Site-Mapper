CREATE TABLE IF NOT EXISTS telemetry_lifecycle_ranges (
  lifecycle_range_id UUID PRIMARY KEY,
  dataset TEXT NOT NULL,
  rollup_resolution TEXT NOT NULL DEFAULT 'HOURLY',
  range_start TIMESTAMPTZ NOT NULL,
  range_end TIMESTAMPTZ NOT NULL,
  provenance_family TEXT NOT NULL DEFAULT '*',
  schema_version INTEGER NOT NULL DEFAULT 1,
  revision INTEGER NOT NULL DEFAULT 1,
  state TEXT NOT NULL
    CHECK (state IN (
      'OPEN','FINALIZED','VERIFIED','FROZEN',
      'ARCHIVE_COMMITTED','RAW_RETIREMENT_READY','RAW_DROPPED',
      'RECONCILIATION_REQUESTED','SUPERSEDED'
    )),
  p5_migration_run_id UUID,
  rollup_revision INTEGER,
  raw_watermark JSONB NOT NULL DEFAULT '{}'::jsonb,
  freeze_digest TEXT,
  refresh_strategy TEXT,
  policy_fingerprint TEXT,
  archive_id UUID REFERENCES telemetry_archive_catalog(archive_id),
  verification_ref JSONB NOT NULL DEFAULT '{}'::jsonb,
  frozen_at TIMESTAMPTZ,
  archive_committed_at TIMESTAMPTZ,
  retirement_ready_at TIMESTAMPTZ,
  raw_dropped_at TIMESTAMPTZ,
  created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
  updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
  CHECK (range_end > range_start),
  UNIQUE (
    dataset, rollup_resolution, range_start, range_end,
    provenance_family, revision
  )
);

CREATE INDEX IF NOT EXISTS telemetry_lifecycle_ranges_state_idx
  ON telemetry_lifecycle_ranges (dataset, state, range_start);

CREATE TABLE IF NOT EXISTS telemetry_lifecycle_events (
  lifecycle_event_id UUID PRIMARY KEY,
  lifecycle_range_id UUID NOT NULL
    REFERENCES telemetry_lifecycle_ranges(lifecycle_range_id),
  dataset TEXT NOT NULL,
  range_start TIMESTAMPTZ NOT NULL,
  range_end TIMESTAMPTZ NOT NULL,
  previous_state TEXT,
  new_state TEXT NOT NULL,
  rollup_revision INTEGER,
  raw_watermark JSONB,
  verification_ref JSONB,
  policy_fingerprint TEXT,
  archive_id UUID,
  actor TEXT,
  reason TEXT NOT NULL,
  error TEXT,
  created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS telemetry_lifecycle_events_range_idx
  ON telemetry_lifecycle_events (dataset, range_start, range_end, created_at);

CREATE TABLE IF NOT EXISTS telemetry_lifecycle_safety (
  storage_domain TEXT PRIMARY KEY,
  status TEXT NOT NULL
    CHECK (status IN ('HEALTHY','DEGRADED','BLOCKED')),
  expected_timescale_version TEXT NOT NULL,
  actual_timescale_version TEXT,
  postgres_version TEXT,
  policy_fingerprint TEXT,
  diagnostics JSONB NOT NULL DEFAULT '{}'::jsonb,
  restore_reconciliation_required BOOLEAN NOT NULL DEFAULT FALSE,
  last_audit_at TIMESTAMPTZ,
  updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

INSERT INTO telemetry_dataset_watermark
  (dataset, resolution, available_from, available_to, metadata)
VALUES
  ('telemetry_samples', 'RAW', NULL, NULL, '{"schemaVersion":1}'::jsonb),
  ('telemetry_entity_samples', 'RAW', NULL, NULL, '{"schemaVersion":1}'::jsonb)
ON CONFLICT DO NOTHING;

COMMENT ON TABLE telemetry_lifecycle_ranges IS
  'P8 explicit range lifecycle. RAW drop requires RAW_RETIREMENT_READY.';
COMMENT ON TABLE telemetry_lifecycle_events IS
  'Permanent P8 lifecycle transition audit ledger.';
