CREATE TABLE IF NOT EXISTS telemetry_capacity_profiles (
  capacity_profile_id UUID PRIMARY KEY,
  storage_domain TEXT NOT NULL,
  status TEXT NOT NULL
    CHECK (status IN ('DRAFT','APPROVED','DRIFTED','REVOKED')),
  filesystem_capacity_bytes BIGINT NOT NULL CHECK (filesystem_capacity_bytes > 0),
  permanent_history_horizon_years DOUBLE PRECISION NOT NULL
    CHECK (permanent_history_horizon_years > 0),
  minimum_raw_window_seconds BIGINT NOT NULL
    CHECK (minimum_raw_window_seconds >= 0),
  thresholds JSONB NOT NULL,
  measurements JSONB NOT NULL DEFAULT '{}'::jsonb,
  assumptions JSONB NOT NULL DEFAULT '{}'::jsonb,
  approved_by TEXT,
  approved_at TIMESTAMPTZ,
  created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
  updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE UNIQUE INDEX IF NOT EXISTS telemetry_capacity_one_approved_domain_idx
  ON telemetry_capacity_profiles (storage_domain)
  WHERE status = 'APPROVED';

CREATE TABLE IF NOT EXISTS telemetry_retention_policy (
  dataset TEXT PRIMARY KEY,
  retention_class TEXT NOT NULL
    CHECK (retention_class IN (
      'RAW_RETIRABLE',
      'RAW_ARCHIVE_REQUIRED',
      'PERMANENT',
      'PROTECTED_NO_POLICY'
    )),
  archive_policy TEXT NOT NULL DEFAULT 'NONE'
    CHECK (archive_policy IN ('NONE','OPTIONAL','REQUIRED')),
  enabled BOOLEAN NOT NULL DEFAULT FALSE,
  updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
  updated_by TEXT
);

INSERT INTO telemetry_retention_policy
  (dataset, retention_class, archive_policy, enabled)
VALUES
  ('telemetry_samples', 'RAW_RETIRABLE', 'NONE', FALSE),
  ('telemetry_entity_samples', 'PROTECTED_NO_POLICY', 'NONE', FALSE),
  ('industrial_observations', 'PROTECTED_NO_POLICY', 'NONE', FALSE)
ON CONFLICT (dataset) DO NOTHING;

CREATE TABLE IF NOT EXISTS telemetry_retention_holds (
  hold_id UUID PRIMARY KEY,
  dataset TEXT,
  range_start TIMESTAMPTZ,
  range_end TIMESTAMPTZ,
  active BOOLEAN NOT NULL DEFAULT TRUE,
  reason TEXT NOT NULL,
  actor TEXT,
  created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
  released_at TIMESTAMPTZ,
  CHECK (
    range_start IS NULL
    OR range_end IS NULL
    OR range_end > range_start
  )
);

CREATE INDEX IF NOT EXISTS telemetry_retention_holds_lookup_idx
  ON telemetry_retention_holds (active, dataset, range_start, range_end);

CREATE TABLE IF NOT EXISTS telemetry_guardian_authorizations (
  authorization_id UUID PRIMARY KEY,
  storage_domain TEXT NOT NULL,
  acceptance_run_id TEXT NOT NULL,
  capacity_profile_id UUID NOT NULL
    REFERENCES telemetry_capacity_profiles(capacity_profile_id),
  dataset_allowlist JSONB NOT NULL,
  evidence JSONB NOT NULL,
  active BOOLEAN NOT NULL DEFAULT TRUE,
  authorized_by TEXT NOT NULL,
  authorized_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
  revoked_at TIMESTAMPTZ
);

CREATE UNIQUE INDEX IF NOT EXISTS telemetry_guardian_one_active_auth_idx
  ON telemetry_guardian_authorizations (storage_domain)
  WHERE active = TRUE;

CREATE TABLE IF NOT EXISTS telemetry_guardian_cycles (
  cycle_id UUID PRIMARY KEY,
  storage_domain TEXT NOT NULL,
  guardian_version TEXT NOT NULL,
  mode TEXT NOT NULL CHECK (mode IN ('OBSERVE','DRY_RUN','ACTIVE')),
  pressure_state TEXT NOT NULL
    CHECK (pressure_state IN (
      'NORMAL','HIGH','EMERGENCY','BLOCKED','PAUSED','UNCONFIGURED'
    )),
  filesystem_before JSONB,
  filesystem_after JSONB,
  database_bytes BIGINT,
  eligible_bytes BIGINT NOT NULL DEFAULT 0,
  blocked_bytes BIGINT NOT NULL DEFAULT 0,
  oldest_eligible_at TIMESTAMPTZ,
  action_count INTEGER NOT NULL DEFAULT 0,
  reclaimed_bytes BIGINT NOT NULL DEFAULT 0,
  blocked_reason TEXT,
  error TEXT,
  started_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
  completed_at TIMESTAMPTZ,
  heartbeat_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS telemetry_guardian_cycles_recent_idx
  ON telemetry_guardian_cycles (storage_domain, started_at DESC);

CREATE TABLE IF NOT EXISTS telemetry_retirement_actions (
  action_id UUID PRIMARY KEY,
  cycle_id UUID NOT NULL REFERENCES telemetry_guardian_cycles(cycle_id),
  dataset TEXT NOT NULL,
  chunk_schema TEXT NOT NULL,
  chunk_name TEXT NOT NULL,
  range_start TIMESTAMPTZ NOT NULL,
  range_end TIMESTAMPTZ NOT NULL,
  state TEXT NOT NULL
    CHECK (state IN ('INTENT','SUCCESS','FAILED','RECONCILED','DRY_RUN')),
  reason TEXT NOT NULL,
  emergency_window_breach BOOLEAN NOT NULL DEFAULT FALSE,
  estimated_reclaim_bytes BIGINT,
  actual_reclaimed_bytes BIGINT,
  eligibility_evidence JSONB NOT NULL,
  archive_id UUID,
  filesystem_before JSONB,
  filesystem_after JSONB,
  error TEXT,
  started_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
  completed_at TIMESTAMPTZ
);

ALTER TABLE telemetry_retirement_actions
  DROP CONSTRAINT IF EXISTS telemetry_retirement_actions_dataset_chunk_schema_chunk_name_state_key;

CREATE UNIQUE INDEX IF NOT EXISTS telemetry_retirement_one_open_intent_idx
  ON telemetry_retirement_actions (dataset, chunk_schema, chunk_name)
  WHERE state = 'INTENT';

CREATE TABLE IF NOT EXISTS telemetry_guardian_runtime_state (
  storage_domain TEXT PRIMARY KEY,
  requested_mode TEXT NOT NULL DEFAULT 'OBSERVE',
  effective_mode TEXT NOT NULL DEFAULT 'OBSERVE',
  pressure_state TEXT NOT NULL DEFAULT 'UNCONFIGURED',
  paused_reason TEXT,
  last_successful_cycle_at TIMESTAMPTZ,
  last_error TEXT,
  emergency_window_breach_count BIGINT NOT NULL DEFAULT 0,
  updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

COMMENT ON TABLE telemetry_retirement_actions IS
  'P6 permanent two-phase retirement audit. This table is never a retention candidate.';
COMMENT ON TABLE telemetry_guardian_authorizations IS
  'ACTIVE authorization produced only after P10/P11 approval; configuration flags alone are insufficient.';
