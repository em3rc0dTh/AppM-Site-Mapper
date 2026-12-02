CREATE TABLE IF NOT EXISTS telemetry_acceptance_gate_registry (
  gate_id TEXT PRIMARY KEY,
  gate_name TEXT NOT NULL,
  expected_result TEXT NOT NULL,
  severity TEXT NOT NULL
    CHECK (severity IN ('ACTIVE_BLOCKER','RELEASE_BLOCKER','CONDITIONAL')),
  severity_contract TEXT NOT NULL,
  contract_version TEXT NOT NULL,
  updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE TABLE IF NOT EXISTS telemetry_acceptance_runs (
  acceptance_run_id UUID PRIMARY KEY,
  release_sha TEXT NOT NULL,
  environment_id TEXT NOT NULL,
  storage_domain TEXT NOT NULL,
  schema_version TEXT NOT NULL,
  postgres_version TEXT NOT NULL,
  timescale_version TEXT NOT NULL,
  guardian_version TEXT NOT NULL,
  capacity_profile_id UUID NOT NULL
    REFERENCES telemetry_capacity_profiles(capacity_profile_id),
  modbus_contract_version TEXT NOT NULL,
  modbus_contract_sha256 TEXT NOT NULL,
  config_hashes JSONB NOT NULL DEFAULT '{}'::jsonb,
  applicability_context JSONB NOT NULL DEFAULT '{}'::jsonb,
  gate_contract JSONB NOT NULL,
  status TEXT NOT NULL
    CHECK (status IN ('RUNNING','PASSED','FAILED','BLOCKED')),
  certification_state TEXT NOT NULL
    CHECK (certification_state IN (
      'NOT_READY',
      'SHADOW_CERTIFIED',
      'READ_PRIMARY_CERTIFIED',
      'RETENTION_DRY_RUN_CERTIFIED',
      'ACTIVE_RETENTION_CERTIFIED'
    )),
  operator_identity TEXT NOT NULL,
  started_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
  completed_at TIMESTAMPTZ,
  updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS telemetry_acceptance_runs_recent_idx
  ON telemetry_acceptance_runs (environment_id, started_at DESC);

CREATE TABLE IF NOT EXISTS telemetry_acceptance_gate_results (
  acceptance_run_id UUID NOT NULL
    REFERENCES telemetry_acceptance_runs(acceptance_run_id),
  gate_id TEXT NOT NULL
    REFERENCES telemetry_acceptance_gate_registry(gate_id),
  severity TEXT NOT NULL,
  result TEXT NOT NULL
    CHECK (result IN ('PASS','FAIL','BLOCKED','NOT_APPLICABLE')),
  applicability JSONB NOT NULL DEFAULT '{}'::jsonb,
  evidence JSONB NOT NULL DEFAULT '{}'::jsonb,
  tolerance JSONB NOT NULL DEFAULT '{}'::jsonb,
  owner TEXT,
  executed_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
  PRIMARY KEY (acceptance_run_id, gate_id)
);

CREATE TABLE IF NOT EXISTS telemetry_acceptance_artifacts (
  acceptance_run_id UUID NOT NULL
    REFERENCES telemetry_acceptance_runs(acceptance_run_id),
  artifact_type TEXT NOT NULL,
  artifact_ref TEXT NOT NULL,
  sha256 TEXT,
  metadata JSONB NOT NULL DEFAULT '{}'::jsonb,
  created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
  PRIMARY KEY (acceptance_run_id, artifact_type, artifact_ref)
);

COMMENT ON TABLE telemetry_acceptance_runs IS
  'P11 versioned technical certification run; only PASSED ACTIVE_RETENTION_CERTIFIED runs may authorize Guardian ACTIVE.';
