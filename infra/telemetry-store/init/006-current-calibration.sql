ALTER TABLE telemetry_samples
  ADD COLUMN IF NOT EXISTS raw_current_a DOUBLE PRECISION,
  ADD COLUMN IF NOT EXISTS current_calibration_factor DOUBLE PRECISION,
  ADD COLUMN IF NOT EXISTS current_calibration_version TEXT;

COMMENT ON COLUMN telemetry_samples.current_a IS
  'Operational/effective current after Site Mapper calibration when calibration is active.';
COMMENT ON COLUMN telemetry_samples.raw_current_a IS
  'Original source current before Site Mapper calibration.';
COMMENT ON COLUMN telemetry_samples.current_calibration_factor IS
  'Multiplicative factor used to obtain current_a from raw_current_a.';
COMMENT ON COLUMN telemetry_samples.current_calibration_version IS
  'Version identifier (CAL-NNN) applied to this historical sample.';
