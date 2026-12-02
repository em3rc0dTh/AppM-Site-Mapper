CREATE TABLE IF NOT EXISTS telemetry_migration_runs (
  migration_run_id UUID PRIMARY KEY,
  migration_version TEXT NOT NULL,
  release_id TEXT NOT NULL,
  mode TEXT NOT NULL
    CHECK (mode IN (
      'LEGACY_ONLY',
      'DUAL_WRITE_SHADOW',
      'NEW_READ_SHADOW',
      'NEW_READ_PRIMARY',
      'RETENTION_ELIGIBLE'
    )),
  status TEXT NOT NULL
    CHECK (status IN ('RUNNING','PAUSED','COMPLETED','FAILED')),
  t0 TIMESTAMPTZ NOT NULL,
  source_inventory JSONB NOT NULL DEFAULT '{}'::jsonb,
  cursors JSONB NOT NULL DEFAULT '{}'::jsonb,
  counters JSONB NOT NULL DEFAULT '{}'::jsonb,
  errors JSONB NOT NULL DEFAULT '[]'::jsonb,
  report JSONB NOT NULL DEFAULT '{}'::jsonb,
  operator_identity TEXT,
  started_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
  completed_at TIMESTAMPTZ,
  updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE UNIQUE INDEX IF NOT EXISTS telemetry_migration_one_running_idx
  ON telemetry_migration_runs ((status))
  WHERE status = 'RUNNING';

CREATE TABLE IF NOT EXISTS telemetry_migration_ranges (
  migration_run_id UUID NOT NULL REFERENCES telemetry_migration_runs(migration_run_id),
  dataset TEXT NOT NULL,
  range_start TIMESTAMPTZ NOT NULL,
  range_end TIMESTAMPTZ NOT NULL,
  state TEXT NOT NULL
    CHECK (state IN (
      'UNSCANNED',
      'SCANNED',
      'BACKFILLED',
      'RECONCILED',
      'VERIFIED',
      'FROZEN',
      'PARTIAL',
      'AMBIGUOUS',
      'RECONCILIATION_REQUIRED',
      'FAILED'
    )),
  rows_scanned BIGINT NOT NULL DEFAULT 0,
  rows_written BIGINT NOT NULL DEFAULT 0,
  digest TEXT,
  details JSONB NOT NULL DEFAULT '{}'::jsonb,
  updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
  PRIMARY KEY (migration_run_id, dataset, range_start, range_end)
);

CREATE INDEX IF NOT EXISTS telemetry_migration_ranges_state_idx
  ON telemetry_migration_ranges (dataset, state, range_start);

CREATE TABLE IF NOT EXISTS telemetry_reconciliation_log (
  reconciliation_id UUID PRIMARY KEY,
  migration_run_id UUID REFERENCES telemetry_migration_runs(migration_run_id),
  energy_identity_id TEXT,
  source_identity TEXT,
  range_start TIMESTAMPTZ,
  range_end TIMESTAMPTZ,
  classification TEXT NOT NULL,
  status TEXT NOT NULL
    CHECK (status IN ('OPEN','APPROVED','APPLIED','REJECTED')),
  before_state JSONB,
  after_state JSONB,
  evidence JSONB NOT NULL DEFAULT '{}'::jsonb,
  reason TEXT NOT NULL,
  actor TEXT,
  created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
  applied_at TIMESTAMPTZ
);

CREATE UNIQUE INDEX IF NOT EXISTS telemetry_reconciliation_dedup_idx
  ON telemetry_reconciliation_log (
    migration_run_id, energy_identity_id, source_identity, classification
  );

COMMENT ON TABLE telemetry_migration_runs IS
  'P5 durable T0/run ledger. Migration is additive and never authorizes RAW deletion.';
COMMENT ON TABLE telemetry_migration_ranges IS
  'P5 resumable range watermarks and reconciliation state.';
