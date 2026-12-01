# CAL-01 — Measurement Calibration Layer

**Status:** Implementation contract  
**Scope:** BFDB circuit-breaker current telemetry

## Purpose

CAL-01 lets Site Mapper apply a versioned multiplicative adjustment to the current measured for one canonical Circuit Breaker Equipment without modifying the MQTT RAW payload.

The customer-facing concept is **Measurement adjustment (%)**. Internally Site Mapper stores the equivalent factor:

```text
factor = 1 + adjustmentPercent / 100
effectiveCurrentA = rawCurrentA * factor
```

Calibration belongs to the breaker Equipment/channel, not to a whole QDF and not to a current range.

## Non-negotiable invariants

1. MQTT RAW remains evidence and is never overwritten.
2. At most one calibration version is `ACTIVE` for a breaker.
3. A changed adjustment creates a new immutable `CAL-NNN` version.
4. The previous active version becomes `SUPERSEDED` with `validTo`.
5. Current is calibrated exactly once.
6. Power is derived from the effective current: `abs(V * I_effective)`.
7. Site Mapper-derived energy integrates the effective power.
8. Panel, breaker detail, connection diagrams, power paths, aggregation and alarms consume the same effective current.
9. Modbus/Metasys receives the effective current/power produced by the accepted runtime path.
10. Timescale keeps effective current together with RAW current, factor and calibration version.
11. Historical rows are not silently rewritten after a later calibration change.

## Runtime

```text
field source
  -> MQTT RAW
  -> validation / binding / normalization
  -> identify canonical Circuit Breaker Equipment
  -> active calibration lookup
  -> currentA = rawCurrentA * factor
  -> derive power / energy
  -> Latest State
     |- operational UI
     |- alarms / aggregation
     |- Timescale
     |- Modbus TCP -> Metasys
```

No calibration is performed in React and no consumer applies a second factor.

## Equipment persistence

The canonical breaker Equipment stores a version list:

```text
currentCalibration.versions[]
  version      CAL-001, CAL-002, ...
  factor       positive multiplicative factor
  validFrom    activation timestamp
  validTo      closing timestamp when superseded
  status       ACTIVE | SUPERSEDED
```

An unchanged adjustment does not create another version.

## Historical persistence

`telemetry_samples.current_a` is the operational/effective current.

CAL-01 adds:

- `raw_current_a`
- `current_calibration_factor`
- `current_calibration_version`

The raw MQTT envelope continues to be retained independently by the existing evidence path.

## Commissioning policy

Field measurement quality and application delivery are separate concerns.

- QDF2 can be commissioned with factors supported by the repeated Fluke campaign.
- QDF4/QDF5 must not inherit QDF2 factors by assumption.
- Until a channel receives an approved factor, no calibration means an effective factor of 1.0000.
- Earlier one-sample QDF4/QDF5 observations may be used as shadow evidence, not silently activated as certified calibration.

This policy allows CAL-01 software delivery without waiting for every field measurement.

## Failure behavior

If calibration data is absent, invalid or ambiguous (for example more than one ACTIVE version), runtime fails closed to the uncalibrated source metric rather than guessing a factor.

See also [CAL-01 UI contract](../ui/measurement-calibration-ui.md) and the [Telemetry Contract](../telemetry/contract.md).
