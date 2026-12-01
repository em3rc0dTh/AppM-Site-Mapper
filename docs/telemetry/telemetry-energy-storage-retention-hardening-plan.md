# Site Mapper — Telemetry Energy & Storage Retention Hardening

**Status:** PLAN / no implementation  
**Planning branch:** `plan/telemetry-energy-storage-retention-hardening`  
**Target repository:** `em3rc0dTh/AppM-Site-Mapper`  
**Scope type:** hardening/fix, not a new product generation  
**Date:** 2026-12-01

## 1. Objective

Keep Site Mapper telemetry operational under finite storage while preserving:

- current V/I/P/E state;
- durable energy lifetime;
- historical V/I/P behavior;
- historical energy consumption;
- hierarchy and topology context;
- Modbus/Metasys compatibility;
- auditability and cold archive capability.

Storage pressure, not calendar age alone, is the primary compaction trigger. A minimum recent RAW window will be guaranteed by capacity planning; emergency policy must protect ingestion and the operating system without deleting the only surviving representation of any historical period.

## 2. Existing baseline in main

The current contracts already establish the following:

- BFDB/QDF operational voltage and current are authoritative source measurements.
- Power is Site Mapper-derived from coherent V/I as positive magnitude.
- Energy is Site Mapper-derived by trapezoidal integration over real accepted intervals.
- The existing maximum eligible integration gap is 120 seconds.
- Device/gateway P/EP fields remain preserved as raw evidence and do not currently govern operational LIVE/history/Modbus.
- `snmp_feed_energy_state` already provides a durable per-feed accumulator for the SNMP/Eltek path.
- QDF E1 energy is a historical-window contract; its documentation explicitly leaves a durable lifetime counter as post-RFP hardening.
- Historical windows currently exposed by the telemetry store are `24h`, `7d`, `15d`, and `1M`.
- The current generic history query averages `energy_kwh`; this cannot remain the lifetime/period-energy semantic once the lifetime contract is formalized.
- Modbus/Metasys addresses, units and FLOAT32 wire representation are already frozen and must not be changed by this hardening.

Relevant existing documents:

- `docs/telemetry/contract.md`
- `docs/telemetry/bfdb-derived-electrical-contract.md`
- `docs/telemetry/qdf-total-energy-e1.md`
- `docs/telemetry/qdf-unified-vipe-contract.md`
- `docs/telemetry/modbus-tcp-output.md`
- `docs/telemetry/metasys-register-map.md`

## 3. Non-goals

This hardening does not:

- change MQTT or SNMP transport;
- change Acrel field payloads;
- change breaker identities;
- change Modbus addresses or engineering units;
- change Metasys function-code behavior;
- make raw device P/EP authoritative without separate field certification;
- modify topology/CAS/Blueprint behavior;
- introduce a Site Mapper product-generation version bump;
- delete any RAW data before the full lifecycle path is certified.

## 4. P0 — Frozen electrical semantics

### 4.1 Canonical breaker metrics

| Metric | Canonical meaning | Canonical unit | Authority |
| --- | --- | --- | --- |
| `voltage_v` | accepted instantaneous voltage | V | commissioned source |
| `current_a` | accepted/calibrated instantaneous current | A | commissioned source + calibration |
| `power_w` | instantaneous positive consumption power | W | Site Mapper derived from coherent V/I |
| `energy_delta_kwh` | energy accepted for one valid interval | kWh | Site Mapper integration |
| `energy_lifetime_kwh` | durable logical accumulated energy | kWh | Site Mapper canonical state |
| `energy_window_kwh` | sum of valid deltas within a requested interval | kWh | historical query/rollup |
| `energy_meter_raw_kwh` | optional source-reported meter evidence | kWh | evidence only until separately certified |

Power remains:

`power_w = abs(voltage_v * current_a)`

Energy delta remains trapezoidal over the real interval:

`delta_kwh = ((previous_power_w + current_power_w) / 2) * delta_seconds / 3_600_000`

Only positive intervals within the approved integration gap are eligible. Gaps are not invented as zero consumption.

### 4.2 Lifetime invariant

`energy_lifetime_kwh`:

- never resets because of day/month/year boundaries;
- survives application restart;
- is not reconstructed from frontend state;
- is not recalculated from historical chart buckets;
- is idempotent under duplicate delivery;
- advances only from an accepted interval;
- is protected from out-of-order samples;
- remains independent of RAW retention;
- may use an epoch/event ledger for resets, source replacement or future physical-meter certification.

Source-specific migration baseline:

- SNMP/Eltek: existing durable `snmp_feed_energy_state` is the first baseline candidate.
- BFDB/MQTT: the latest explicitly Site Mapper-derived historian energy is the baseline candidate under the existing contract.
- Raw `EP` fields are never silently adopted as lifetime authority.

### 4.3 Hierarchical semantics

No single ambiguous "aggregate" operation is allowed.

For a parent object (Panel / Frame / Shelf / Chassis / QDF):

- Voltage is never summed. It remains source/bus coherent and may expose avg/min/max summaries where the existing UI explicitly presents a summary.
- Total Current is the sum of unique compatible child circuits when the UI/API explicitly requests TOTAL.
- Average Current is an independent metric and must be labelled AVG when the current UI requires a mean.
- Total Power is the sum of unique child circuit power.
- Average Power is separate and explicitly labelled AVG.
- Total Energy is the sum of unique child circuit period/lifetime contribution.
- Average Energy, if retained for compatibility in a screen, is explicitly labelled AVG and never reused as TOTAL.
- Quality derives from child coverage/validity and cannot be fabricated from missing values.
- A circuit appearing in several diagrams contributes once to the electrical aggregate.

Historical membership follows the topology recorded at observation/rollup time. Moving a breaker later does not rewrite past parent totals.

## 5. P1 — Canonical energy state

**P1 status:** planned/frozen for implementation design. No code or schema change is authorized by this section alone.

P1 turns the existing per-source integration behavior into one explicit canonical energy state machine. It preserves the already-certified principles in `main`: V/I are the operational authority, power is derived from coherent V/I, energy is integrated trapezoidally, gaps are not invented, duplicates/out-of-order data do not advance the accumulator, and durable state survives process restart.

### 5.1 Ownership and identity

Energy lifetime belongs to the **canonical electrical circuit/breaker identity**, not to a UI component, chart, Timescale bucket, Modbus register, MQTT topic, SNMP OID or current transport source.

Logical ownership:

`canonical circuit/breaker -> canonical energy state`

A source identity is provenance/authority input to that state. A source replacement must not silently create a second lifetime counter for the same electrical circuit.

Current authority remains:

`accepted V/I -> Site Mapper power -> Site Mapper energy`

Raw Acrel/device `P/EP` remains audit evidence only until a separate certification explicitly changes authority.

### 5.2 Canonical logical state

The implementation must expose the following logical state even if the physical schema is later split across more than one table:

- `energy_identity_id` — stable canonical circuit/breaker energy identity;
- `epoch_id` — continuity/provenance epoch;
- `authority_version` — which certified authority rule owns the interval;
- `source_identity` — currently accepted source;
- `last_event_key` — last accepted/idempotent event identity where applicable;
- `last_integration_at` — monotonic timestamp used by the integrator;
- `last_observed_at` — source observation timestamp for evidence;
- `last_received_at` — Site Mapper receipt timestamp;
- `last_power_w` — previous eligible power anchor, nullable;
- `energy_lifetime_kwh` — non-negative durable logical lifetime;
- `covered_seconds` — total time represented by accepted integration intervals;
- `integrated_intervals` — count of accepted energy intervals;
- `gap_intervals` — count of intervals deliberately not integrated because continuity was not trustworthy;
- `quality` — canonical state quality;
- `calibration_version` — current effective calibration identity;
- `updated_at` — durable state update timestamp.

This is a logical contract. Exact SQL types and table boundaries are decided in the implementation/schema plan.

### 5.3 Integration clock

The energy integrator never assumes a fixed sample period such as 5 minutes.

Each source adapter supplies one explicit `integration_at` clock that must be monotonic for accepted energy progression. The adapter must not alternate between device time and receive time for the same energy identity.

The current SNMP/Eltek implementation advances energy from real `received_at` intervals; this behavior remains the compatibility baseline unless a later source-specific certification deliberately changes it.

The current integration-gap baseline is 120 seconds. It becomes a **source/authority profile value**, not an assumption that every source samples every 120 seconds. If a commissioned source legitimately publishes more slowly, its maximum eligible gap must be explicitly certified above its normal cadence before energy can integrate across that interval.

### 5.4 Atomicity and idempotency

One source event may advance one canonical energy identity at most once.

For each accepted event, the durable operation is conceptually one transaction:

```text
validate source event
-> establish idempotency/event identity
-> acquire canonical progression lock
-> classify transition
-> persist RAW/history evidence
-> persist accepted energy delta when eligible
-> update lifetime/current energy state
-> advance progression cursor
-> COMMIT
```

A crash before commit advances nothing. A retry after a successful commit is recognized as already committed.

Existing SNMP behavior already provides a useful pattern:

- one monotonic source cursor;
- a payload hash for the source/observation;
- same observation + same hash => already committed;
- same observation + different hash => conflict/tampering;
- older observation => out-of-order rejection;
- row locking inside the PostgreSQL transaction.

MQTT must have equivalent idempotency at the canonical energy boundary. Existing message IDs and point/time uniqueness may be inputs, but the implementation must not rely on frontend deduplication.

### 5.5 Transition state machine

| Event / condition | Energy delta | Lifetime action | Next anchor / state | Required evidence |
| --- | ---: | --- | --- | --- |
| First valid sample on a genuinely new commissioned identity | 0 | initialize approved baseline | set time + power | commissioning/baseline |
| Normal consecutive valid sample, `0 < dt <= max_gap` | trapezoidal delta | add exactly once | current time + power | accepted interval |
| Exact duplicate already committed | 0 | no change | no change | duplicate/no-op |
| Same logical event identity but different payload | 0 | no change | no change | conflict/tamper alarm |
| Out-of-order sample older than progression cursor | 0 | no change | no change | out-of-order evidence |
| Gap larger than `max_gap` | 0 | carry lifetime | current valid sample becomes new anchor | gap/coverage loss |
| Missing/invalid V or I | 0 | carry lifetime | invalidate power anchor | invalid/coverage loss |
| Explicit numeric V=0 or I=0, otherwise valid | valid integration, possibly zero | advance normally | current power may be 0 | valid zero |
| Calibration version changes | 0 across the boundary | carry lifetime | current calibrated sample becomes new anchor | calibration-boundary event |
| Source replacement for same circuit | 0 across the boundary | carry lifetime | new epoch + new source anchor | source-change event |
| Authority rule changes | 0 across the boundary | carry lifetime | new epoch + new authority anchor | authority-change event |
| Process restart with durable state present | none by restart itself | restore exact lifetime | restore durable anchor/state | restart recovery |
| Durable state missing for a previously commissioned identity | 0 | **do not assume zero** | reconciliation required | degraded/repair event |
| Future authoritative physical meter resets/rolls over | no negative delta | carry logical lifetime through offset/epoch | new meter epoch | meter reset/rollover evidence |
| Manual reconciliation | explicit controlled adjustment only | auditable correction | state per approved repair | before/after/reason/actor/evidence |

### 5.6 Normal transition

For two consecutive eligible samples under the same continuity segment:

```text
dt_seconds = current.integration_at - previous.integration_at

delta_kwh =
  ((previous.power_w + current.power_w) / 2)
  * dt_seconds
  / 3_600_000

new_lifetime_kwh =
  previous_lifetime_kwh + delta_kwh
```

Required conditions:

- both power anchors are finite and valid;
- `dt_seconds > 0`;
- `dt_seconds <= max_integration_gap_seconds`;
- continuity authority is unchanged;
- no source/authority/calibration boundary explicitly breaks the interval;
- the event has not already been committed.

The delta is always non-negative under the current consumption-magnitude contract.

### 5.7 Duplicate and conflict semantics

Duplicate handling is not based only on timestamp equality.

The implementation distinguishes:

**Replay / duplicate**

Same canonical event identity and same canonical payload.

Result:

- no new RAW duplicate where uniqueness forbids it;
- no new energy delta;
- no lifetime mutation;
- success/idempotent response.

**Conflicting replay**

Same canonical event identity but materially different canonical payload.

Result:

- no energy mutation;
- no cursor advance;
- conflict/tamper evidence;
- operator-visible diagnostic where appropriate.

This prevents a retry from becoming a second consumption interval.

### 5.8 Out-of-order semantics

An observation older than the accepted progression cursor cannot mutate:

- `last_integration_at`;
- `last_power_w`;
- `energy_lifetime_kwh`;
- epoch;
- current operational state.

If a source-specific forensic path retains an out-of-order RAW observation, it remains evidence only. It does not automatically rewrite previously finalized energy.

Historical correction of old energy is a reconciliation operation, not normal ingestion.

### 5.9 Gap semantics

A gap larger than the certified maximum integration gap is a **coverage gap**, not zero consumption.

Example:

```text
10:00 valid
10:01 valid
10:10 valid  <- gap exceeds profile
```

The interval crossing the gap contributes:

`energy_delta_kwh = 0`

but this means **unknown/uncovered**, not "the load consumed zero".

The current valid sample becomes the new future anchor so normal integration can resume with the next eligible sample.

Rollups must preserve the lost coverage.

### 5.10 Invalid-sample semantics

If coherent V/I cannot produce valid power:

- LIVE V or I may still be exposed according to their own quality;
- power is unavailable/invalid for energy integration;
- lifetime remains unchanged;
- the power anchor becomes invalid/null;
- the next valid sample establishes a new anchor rather than bridging across the invalid period.

An explicit measured zero is not missing data. A valid zero participates normally in trapezoidal integration.

### 5.11 Calibration boundary

Historical processed values are never silently recomputed because a new calibration factor is introduced.

When `calibration_version` changes:

1. the previous lifetime is carried forward unchanged;
2. the crossing interval is not integrated;
3. the first sample under the new calibration becomes the new anchor;
4. the boundary is recorded;
5. all future deltas use the new effective current/power.

This intentionally sacrifices one uncertain crossing interval rather than mixing two calibration regimes and pretending the transition is physically known.

If a later controlled recalibration/backfill is desired, it is a separate reconciliation workflow with provenance.

### 5.12 Restart and recovery

Normal restart must be O(1) state recovery, not a full historical reintegration.

If durable canonical energy state exists:

`restart -> reload state -> continue from last durable anchor`

No reset and no re-backfill occurs.

The existing SNMP one-time retained-history backfill is a migration/bootstrap compatibility mechanism. Post-hardening, absence of canonical state for an identity that has prior commissioned history is not interpreted as `0 kWh`.

It becomes:

`RECONCILIATION_REQUIRED`

until an approved baseline is reconstructed from retained Site Mapper-derived evidence.

A genuinely new commissioned circuit may explicitly begin at lifetime zero.

### 5.13 Epoch semantics

An epoch isolates discontinuities in **authority/provenance**, while lifetime remains continuous.

A new epoch is required for at least:

- source replacement where integration continuity cannot be certified;
- authority switch (for example, future change from derived V/I to a certified physical energy register);
- future physical meter reset/rollover when meter energy becomes authoritative;
- controlled manual state reconstruction that establishes a new baseline lineage.

A calibration change is recorded as a continuity boundary and may remain inside the same authority epoch unless implementation review shows a stronger provenance boundary is required.

Epoch change never means lifetime reset.

Conceptually:

```text
epoch 1 lifetime end = 18,482.37 kWh
source/authority boundary
epoch 2 starts
lifetime still        = 18,482.37 kWh
```

### 5.14 Source replacement

A transport or sensor/source identity may change while the physical circuit remains the same.

Therefore:

`source_identity != energy_identity_id`

On source replacement:

- retain logical lifetime;
- close the old provenance epoch;
- do not trapezoid-integrate old-source power against first new-source power;
- create/activate the new source epoch;
- first valid new-source sample establishes the new anchor;
- continue lifetime from that point.

This prevents double lifetime counters when hardware or transport changes.

### 5.15 Future physical-meter authority

Today raw source energy registers remain evidence only.

If a future certification promotes a physical energy register to authority, the promotion requires a versioned authority change. The canonical lifetime then uses an offset/epoch model so a physical reset or unsigned-register rollover cannot make Site Mapper lifetime negative or return to zero.

Conceptually:

```text
logical_lifetime =
  closed_epoch_total
  + current_meter_epoch_delta
```

A decrease in an authoritative raw meter counter is never blindly treated as negative consumption.

### 5.16 Fallback and return to primary authority

Automatic simultaneous accumulation from two authorities is prohibited.

At any instant an energy identity has one active authority version.

If a fallback authority is enabled:

1. close the primary continuity segment;
2. start fallback authority/epoch without cross-boundary integration;
3. accumulate only fallback-approved deltas;
4. on primary recovery, close fallback;
5. start a new primary segment from the carried lifetime;
6. never replay the physical/raw counter over already-accounted fallback time.

This eliminates double counting during failover/recovery.

### 5.17 Manual reconciliation

Lifetime state cannot be silently edited.

A reconciliation must record at least:

- energy identity;
- previous lifetime;
- corrected lifetime/baseline;
- delta/adjustment;
- reason code;
- evidence reference;
- actor/system identity;
- timestamp;
- previous epoch;
- new epoch/version when applicable.

Normal ingestion is paused/serialized against the affected identity while reconciliation commits.

### 5.18 Precision and presentation

Canonical lifetime must use at least 64-bit floating precision or a higher-precision numeric representation selected during schema design.

It must never use Modbus FLOAT32 as persistence authority.

Canonical units remain:

- power: W internally;
- energy: kWh internally.

UI auto-scaling to MWh/GWh is presentation only. Modbus continues its frozen kW/kWh engineering-unit contract.

### 5.19 P1 acceptance scenarios

P1 is implementation-ready only if these scenarios have deterministic expected outcomes:

1. **First sample:** establishes anchor, adds 0 kWh.
2. **Normal interval:** adds exactly one trapezoidal delta.
3. **Replay:** same event twice leaves lifetime unchanged on the second delivery.
4. **Conflicting replay:** rejected without lifetime mutation.
5. **Out-of-order:** rejected/isolated without moving the canonical cursor.
6. **Large gap:** adds 0 kWh, records lost coverage, re-anchors.
7. **Missing V/I:** adds 0 kWh and prevents bridging across the invalid sample.
8. **Valid zero:** remains a valid electrical measurement.
9. **Restart:** lifetime and anchor survive exactly.
10. **Missing durable state with prior history:** becomes reconciliation-required, never silent zero.
11. **Calibration change:** no cross-version integration; lifetime continues.
12. **Source replacement:** no cross-source integration; lifetime continues in new epoch.
13. **Authority failover/recovery:** one active authority at a time; no double counting.
14. **Future meter reset/rollover:** logical lifetime never decreases.
15. **Concurrent ingestion:** serialized/atomic state progression produces the same result as one ordered stream.

### 5.20 P1 frozen invariants

1. `energy_lifetime_kwh(new) >= energy_lifetime_kwh(previous)` except an explicit audited manual reconciliation.
2. One accepted interval contributes at most once.
3. No accepted interval is inferred across an untrusted gap, invalid power anchor, calibration boundary, source boundary or authority boundary.
4. Missing data means unknown coverage, never zero consumption.
5. Restart does not create a new lifetime.
6. Source replacement does not create a new lifetime.
7. Epochs segment provenance; they do not reset lifetime.
8. RAW retention is not required to keep lifetime operational.
9. Historical correction is explicit reconciliation, never silent retroactive mutation.
10. Modbus FLOAT32 is output representation only.
11. The integration cadence is measured from timestamps; no fixed "one sample = N minutes" rule exists.
12. The certified maximum gap is source-profile configuration; the current compatibility baseline is 120 seconds.

## 6. P2 — Current state independent from history

Current operational state must not depend on retaining historical RAW.

Logical current-state grain:

`source + circuit/breaker identity`

Minimum current-state content:

- V;
- I;
- P;
- energy lifetime;
- quality;
- observed timestamp;
- received timestamp;
- source identity;
- calibration version;
- energy epoch/version.

Consumers:

- breaker UI;
- panel/frame/shelf/chassis views;
- Power Path;
- connection diagrams;
- realtime UI;
- Modbus/Metasys.

Acceptance invariant:

> Historical RAW may be removed without changing the current value presented to any operational consumer.

## 7. P3 — Historical rollup contract

### 7.1 Canonical rollup grain

Primary long-term rollups are per canonical circuit/point, not duplicated per every parent level.

The rollup preserves the topology identifiers valid for that historical observation so parent-level queries can aggregate without using today's topology.

### 7.2 V/I/P fields retained per bucket

For voltage, current and power retain at least:

- first;
- last;
- min;
- max;
- avg;
- standard deviation;
- sample count;
- valid sample count;
- coverage/covered seconds;
- quality.

### 7.3 Energy fields retained per bucket

For energy retain:

- lifetime at bucket start where available;
- lifetime at bucket end where available;
- accepted delta/consumption;
- integrated interval count;
- covered seconds;
- quality/coverage;
- energy epoch/version.

Energy is never represented by `AVG(lifetime)`.

### 7.4 Permanent layers

Target online layers:

- RAW / HOT — highest available fidelity, finite;
- HOURLY / WARM — permanent online historical baseline;
- DAILY / WARM — permanent;
- MONTHLY / WARM — permanent;
- CURRENT STATE — permanent;
- ENERGY LIFETIME / EPOCHS — permanent.

Hourly permanence is intentional: it preserves useful V/I/P fluctuation detail for old years even after RAW has been removed.

## 8. P4 — Historical query contract

The UI/API requests time and metric semantics, not a physical table.

Required query capabilities:

- 1 day;
- 7 days;
- 15 days;
- 1 month;
- 1 year;
- explicit `from/to` historical range.

Target fidelity selection:

| Requested range | Preferred response fidelity |
| --- | --- |
| 1 day | RAW when available; hourly fallback |
| 7 days | hourly |
| 15 days | hourly |
| 1 month | hourly when practical; daily fallback |
| 1 year | daily |
| multi-year | daily/monthly adaptive |

A historical 1-day query from 2025 must still work after 2025 RAW deletion; it returns the permanent hourly representation.

The query router must:

- avoid gaps at tier boundaries;
- avoid duplicate points;
- declare returned resolution;
- declare coverage/quality;
- never convert missing observations to zero;
- preserve the existing response contract where compatibility requires it.

## 9. P5 — Backfill and migration

Before destructive retention is enabled:

1. inventory all existing RAW/history sources;
2. derive hourly history from retained RAW;
3. derive daily from canonical hourly;
4. derive monthly from canonical daily/hourly;
5. initialize lifetime state from approved existing Site Mapper-derived sources;
6. reconcile totals across levels;
7. record rejected/unrecoverable periods;
8. freeze an initial historical watermark.

Validation examples:

- sum(hourly energy delta) ~= daily energy;
- sum(daily energy) ~= monthly energy;
- V/I/P min/max bounds remain consistent through rollups;
- historical breaker membership remains attached to the correct parent at that time.

No RAW is deleted during backfill.

## 10. P6 — Storage Guardian

### 10.1 Trigger model

The primary trigger is storage pressure, not record age.

Configuration concepts:

- HIGH_WATER_PERCENT;
- LOW_WATER_PERCENT;
- EMERGENCY_WATER_PERCENT;
- MIN_RAW_RETENTION_WINDOW;
- archive enabled/disabled;
- Guardian mode: `observe` / `dry-run` / `active`.

Exact percentage and minimum RAW window are capacity-planning outputs, not hard-coded in this plan.

### 10.2 High/low-water behavior

When disk usage reaches HIGH WATER:

1. find the oldest eligible RAW chunk;
2. finalize its rollups;
3. validate rollups;
4. satisfy archive policy;
5. freeze the historical period;
6. drop the RAW chunk;
7. verify storage usage;
8. repeat until LOW WATER is reached.

This avoids threshold thrashing.

### 10.3 Minimum RAW guarantee

Normal compaction cannot remove RAW inside the contracted minimum RAW window.

The SSD must be sized so expected workload does not reach HIGH WATER inside that window.

If unexpected growth reaches EMERGENCY WATER while no chunk is normally eligible:

- raise a critical capacity alarm;
- preserve CURRENT/LIFETIME/ROLLUPS;
- execute the explicitly approved emergency survival policy;
- audit any violation of the normal RAW guarantee.

The production policy must choose explicitly between "preserve minimum RAW at all costs" and "preserve ingestion/system survival first". The recommended operational default for Site Mapper is survival-first only at the emergency threshold, with critical audit/alarm.

## 11. P7 — Cold archive

Optional COLD archive stores full-fidelity old RAW outside normal Timescale queries.

Preferred archive format: columnar compressed format such as Parquet.

Each archive requires a manifest containing at least:

- source dataset;
- time range;
- schema version;
- row count;
- file size;
- checksum;
- creation time;
- rollup watermark;
- verification status.

RAW becomes deletable only after the archive can be reopened/read and the checksum/manifest are committed.

Normal Site Mapper historical queries must not depend on COLD. Rehydration is an administrative capability, not the normal query path.

Cold files retained forever on the same operational SSD would eventually reproduce the same capacity problem; external/client storage or an independent cold quota is required.

## 12. P8 — Timescale lifecycle safety

A historical bucket/chunk moves conceptually through:

`OPEN -> FINALIZED -> ARCHIVED(optional) -> FROZEN -> RAW_DROPPED`

A FROZEN period must not be automatically refreshed from deleted RAW in a way that destroys its materialized history.

Destructive lifecycle actions require an audit ledger including:

- chunk/range;
- rows;
- bytes;
- rollup references;
- archive reference/checksum;
- reason;
- disk before;
- disk after;
- timestamp;
- result/error.

## 13. P9 — Modbus / Metasys compatibility

This hardening preserves the existing frozen wire contract:

- FC04;
- existing Unit IDs;
- existing breaker addresses;
- existing QDF total addresses;
- V, A, kW, kWh engineering units;
- FLOAT32/two-register representation;
- existing point ordering.

Internal canonical energy precision may be higher than FLOAT32. Modbus remains an output representation, never the canonical persistence authority.

No automatic kWh -> MWh unit change is permitted on the wire.

Any future need to improve long-term Modbus lifetime precision requires a separately versioned extension, not mutation of existing addresses.

## 14. P10 — Capacity model

Before activation, calculate the required customer storage from:

- number of circuits/signals;
- measured ingest cadence;
- RAW row size;
- index/WAL overhead;
- compression ratio measured on representative data;
- hourly/daily/monthly size;
- operating-system reserve;
- Docker/log reserve;
- Timescale/PostgreSQL maintenance reserve;
- minimum guaranteed RAW window;
- safety factor.

Outputs must include customer-facing sizing examples, e.g. how much RAW guarantee is obtained with candidate SSD capacities.

No HIGH/LOW thresholds are finalized before this exercise.

## 15. P11 — Acceptance gates

The hardening is not eligible for destructive ACTIVE mode until all are demonstrated:

1. duplicate samples do not double-count energy;
2. out-of-order samples do not corrupt lifetime;
3. >120 s gaps do not invent consumption;
4. restart preserves lifetime;
5. calibration changes remain historically attributable;
6. RAW removal does not change latest state;
7. RAW removal does not change Modbus/Metasys current values;
8. 2025-style old historical queries work after RAW removal;
9. V/I/P hourly min/max/avg remain queryable after RAW removal;
10. energy hourly/daily/monthly reconciliation passes;
11. topology moves do not rewrite historical parent attribution;
12. archive checksum/readback passes before destructive action;
13. Guardian stops at LOW WATER;
14. Guardian never deletes a period lacking a verified surviving representation;
15. emergency behavior raises an explicit alarm/audit event;
16. existing 24h/7d/15d/1M functionality remains compatible;
17. new 1Y/from-to query behavior is certified before UI exposure.

## 16. Delivery sequence

Implementation must follow this order:

1. freeze semantic contracts;
2. add canonical lifetime/delta model;
3. separate durable current state;
4. add hourly/daily/monthly rollups;
5. add historical query router;
6. run non-destructive backfill;
7. reconcile old/new history;
8. add Storage Guardian in OBSERVE mode;
9. add archive/manifest verification;
10. run Guardian DRY-RUN under simulated pressure;
11. validate Modbus/Metasys and all UI hierarchy consumers;
12. only then enable destructive ACTIVE mode.

## 17. Branch and merge policy

Current planning work:

`plan/telemetry-energy-storage-retention-hardening`

Only documentation/contract decisions belong here.

After plan approval:

1. merge approved plan into `main`;
2. create a dedicated implementation branch from the then-current integration baseline;
3. implement and validate the complete hardening;
4. merge code to `main` only after acceptance gates pass.

No code, schema, Timescale policy or Modbus change is authorized by this planning document alone.

## 18. Core invariants

1. One accepted electrical interval contributes to lifetime at most once.
2. RAW may be sacrificed; CURRENT, LIFETIME and permanent rollups may not.
3. Storage pressure must never make the operating system/PostgreSQL run out of working space by design.
4. Historical resolution may decrease; historical electrical knowledge must remain queryable.
5. Missing data is not zero.
6. Current topology does not rewrite historical topology.
7. Modbus/Metasys never becomes the canonical persistence source.
8. No data is destroyed until another verified representation of that period exists.
