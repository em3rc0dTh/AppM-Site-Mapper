# CAL-01 — Measurement Calibration UI

**Goal:** expose calibration without expanding the already dense Panel table.

## Panel view

The physical Panel table keeps its existing columns:

```text
POS | BREAKER | V | I | P | E | STATUS | ALARM
```

No RAW, factor, version or edit columns are added.

- `I` shows effective current.
- `P` remains coherent with the effective current.
- A row click continues to open the breaker.

## Circuit Breaker detail

The existing Current card remains the primary reading.

Whenever a current reading exists, the Current card exposes its measurement adjustment state with a small secondary label:

```text
I
9.58 A
Adjustment +6.38%
```

When no explicit calibration version exists, the operational state is still visible as `Adjustment 0.00%` with effective factor `1.0000`. This does not create a synthetic `CAL-NNN` version.

A collapsed **Measurement detail** section is available whenever current telemetry exists and exposes only the explanation needed to audit the displayed value:

```text
Original current   9.01 A
Applied adjustment +6.38%
Equivalent factor  1.0638
Displayed current  9.58 A
```

Calibration version/status are not added to the normal operational surface. LIVE continues to mean telemetry freshness, not calibration state.

## Configure Equipment

For Circuit Breaker Equipment, **CONFIGURE EQUIPMENT** includes:

- Measurement adjustment (%), editable.
- Equivalent factor, read-only.
- Live preview when a breaker reading is available: `RAW A -> resulting A`.

The operator edits the percentage, not `CAL-NNN` and not a database field. Saving through the existing Equipment PATCH creates/supersedes calibration versions internally.

## UX invariants

1. No additional Panel table columns.
2. No calibration mathematics required from the normal operator.
3. The effective value remains the prominent operational value.
4. RAW is available on breaker detail, not repeated across every screen.
5. Version management remains an internal audit mechanism.
6. Changing a factor does not require redeploying Site Mapper.

See [Measurement Calibration Layer](../architecture/measurement-calibration.md).
