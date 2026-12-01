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

The implementation phase will introduce a canonical state boundary with the logical concepts:

- previous accepted observation;
- previous accepted power;
- interval delta;
- lifetime;
- epoch/reconciliation event;
- quality;
- source;
- calibration version;
- last accepted observation time.

Required state-machine cases:

1. normal consecutive sample;
2. duplicate sample;
3. out-of-order sample;
4. gap <= integration limit;
5. gap > integration limit;
6. invalid V or I;
7. calibration-version change;
8. restart/recovery;
9. source replacement;
10. physical meter reset/rollover if meter authority is later certified;
11. fallback estimated energy and later return to primary authority.

No case may silently double count energy.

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
