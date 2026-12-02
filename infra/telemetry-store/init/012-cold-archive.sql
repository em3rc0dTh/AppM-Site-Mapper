CREATE TABLE IF NOT EXISTS telemetry_archive_catalog (
  archive_id UUID PRIMARY KEY,
  archive_version TEXT NOT NULL,
  dataset TEXT NOT NULL,
  source_class TEXT NOT NULL
    CHECK (source_class IN ('CANONICAL_RAW','SOURCE_CAPTURE')),
  range_start TIMESTAMPTZ NOT NULL,
  range_end TIMESTAMPTZ NOT NULL,
  policy TEXT NOT NULL
    CHECK (policy IN ('NONE','OPTIONAL','REQUIRED')),
  backend_type TEXT NOT NULL,
  backend_identity TEXT NOT NULL,
  manifest_locator TEXT,
  manifest_sha256 TEXT,
  state TEXT NOT NULL
    CHECK (state IN (
      'PLANNED','EXPORTING','STAGED','VERIFYING','VERIFIED','COMMITTED',
      'FAILED_EXPORT','FAILED_CHECKSUM','FAILED_READBACK',
      'FAILED_ROWCOUNT','FAILED_SCHEMA','FAILED_BACKEND'
    )),
  row_count BIGINT NOT NULL DEFAULT 0,
  compressed_bytes BIGINT NOT NULL DEFAULT 0,
  source_chunks JSONB NOT NULL DEFAULT '[]'::jsonb,
  p5_migration_refs JSONB NOT NULL DEFAULT '[]'::jsonb,
  p3_rollup_refs JSONB NOT NULL DEFAULT '[]'::jsonb,
  verification JSONB NOT NULL DEFAULT '{}'::jsonb,
  superseded_by UUID REFERENCES telemetry_archive_catalog(archive_id),
  restore_status TEXT,
  last_verification_at TIMESTAMPTZ,
  created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
  verified_at TIMESTAMPTZ,
  committed_at TIMESTAMPTZ,
  updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
  CHECK (range_end > range_start)
);

CREATE INDEX IF NOT EXISTS telemetry_archive_catalog_lookup_idx
  ON telemetry_archive_catalog (dataset, range_start, range_end, state);

CREATE TABLE IF NOT EXISTS telemetry_archive_objects (
  archive_id UUID NOT NULL REFERENCES telemetry_archive_catalog(archive_id),
  object_index INTEGER NOT NULL CHECK (object_index >= 0),
  object_locator TEXT NOT NULL,
  row_count BIGINT NOT NULL CHECK (row_count >= 0),
  compressed_bytes BIGINT NOT NULL CHECK (compressed_bytes >= 0),
  sha256 TEXT NOT NULL,
  schema_fingerprint TEXT NOT NULL,
  first_key JSONB,
  last_key JSONB,
  verification JSONB NOT NULL DEFAULT '{}'::jsonb,
  created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
  PRIMARY KEY (archive_id, object_index),
  UNIQUE (object_locator)
);

CREATE TABLE IF NOT EXISTS telemetry_archive_restore_runs (
  restore_run_id UUID PRIMARY KEY,
  archive_id UUID NOT NULL REFERENCES telemetry_archive_catalog(archive_id),
  mode TEXT NOT NULL CHECK (mode IN ('FORENSIC_EXPORT','ISOLATED_REHYDRATION')),
  target_namespace TEXT,
  status TEXT NOT NULL CHECK (status IN ('PLANNED','RUNNING','VERIFIED','FAILED')),
  evidence JSONB NOT NULL DEFAULT '{}'::jsonb,
  requested_by TEXT,
  started_at TIMESTAMPTZ,
  completed_at TIMESTAMPTZ,
  created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

COMMENT ON TABLE telemetry_archive_catalog IS
  'P7 permanent archive catalog. Only COMMITTED rows satisfy P6 REQUIRED archive gates.';
COMMENT ON TABLE telemetry_archive_objects IS
  'Immutable object-level SHA-256/readback evidence for P7 COLD archives.';
