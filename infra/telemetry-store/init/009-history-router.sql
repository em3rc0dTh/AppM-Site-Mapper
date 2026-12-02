CREATE TABLE IF NOT EXISTS telemetry_dataset_watermark (
  dataset TEXT NOT NULL,
  resolution TEXT NOT NULL
    CHECK (resolution IN ('RAW','HOURLY','DAILY','MONTHLY')),
  available_from TIMESTAMPTZ,
  available_to TIMESTAMPTZ,
  updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
  metadata JSONB NOT NULL DEFAULT '{}'::jsonb,
  PRIMARY KEY (dataset, resolution),
  CHECK (
    available_from IS NULL
    OR available_to IS NULL
    OR available_to >= available_from
  )
);

INSERT INTO telemetry_dataset_watermark
  (dataset, resolution, available_from, available_to, metadata)
VALUES ('telemetry', 'RAW', NULL, NULL, '{"schemaVersion":1}'::jsonb)
ON CONFLICT DO NOTHING;

COMMENT ON TABLE telemetry_dataset_watermark IS
  'P4 bounded availability metadata. Guardian/P5 update it; query routing must not infer tier coverage by unbounded scans.';
