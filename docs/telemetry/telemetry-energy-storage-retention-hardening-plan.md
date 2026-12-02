# Site Mapper — Telemetry Energy & Storage Retention Hardening

**Status:** APPROVED FOR BUILD — user approved 2026-12-02 / no implementation yet  
**Planning branch:** `plan/telemetry-energy-storage-retention-hardening`  
**Target repository:** `em3rc0dTh/AppM-Site-Mapper`  
**Scope type:** hardening/fix, not a new product generation  
**Date:** 2026-12-01  
**Last adversarial audit:** 2026-12-02

## 1. Objective

Keep Site Mapper telemetry operational under finite storage while preserving:

- current V/I/P/E state;
- durable energy lifetime;
- historical V/I/P behavior;
- historical energy consumption;
- hierarchy and topology context;
- Modbus/Metasys compatibility;
- auditability and cold archive capability.

Storage pressure, not calendar age alone, is the primary compaction trigger for **Guardian-managed canonical Timescale RAW**. A minimum recent canonical RAW window will be guaranteed by capacity planning; emergency policy must protect ingestion and the operating system without deleting the only surviving canonical representation of any historical period.

Terminology used by this plan:

- **CANONICAL RAW** — normalized/canonical Timescale history such as `telemetry_samples` and `telemetry_entity_samples`; this is the RAW governed by P3/P5/P6/P8 unless a section says otherwise.
- **SOURCE CAPTURE** — original durable transport evidence, including profiled MQTT/SNMP envelopes held by the industrial capture path (for example Mongo `industrial_events` / `industrial_signal_history` and its durable outbox). This is not interchangeable with canonical Timescale RAW.
- **INDUSTRIAL SERIES** — `industrial_observations`, the normalized industrial signal series. It is currently protected from automatic deletion and is not the full original transport envelope.

The existing SOURCE CAPTURE path has its own retention/TTL behavior. P7/P10/P11 explicitly govern that behavior where full-fidelity source evidence is required; P6 does not pretend that a Timescale chunk drop controls Mongo TTL.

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
- **Period Total Energy** is the sum of unique child `energy_delta_kwh` attributed to that parent under the historical membership valid for the interval.
- A generic parent **lifetime** is not obtained by summing the full lifetime counters of whatever children happen to belong to the parent today when membership can change. A parent lifetime-like value must be reconstructed from temporally attributed child deltas, or be governed by an explicit stable-scope contract.
- The frozen QDF/Metasys circuit-00 Energy behavior in P9 is a separate compatibility contract for its commissioned 96-circuit scope; it must not be generalized into arbitrary topology-parent lifetime semantics.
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

`canonical electrical service/circuit continuity -> canonical energy state`

`energy_identity_id` represents **metering continuity**, not automatically a physical breaker asset UUID, panel position or source identity.

- Replacing a sensor/gateway/source does not change the energy identity.
- Replacing a physical breaker may carry the same energy identity only through an explicit `CONTINUITY_TRANSFER` decision proving that the same logical electrical service/circuit continues.
- Repurposing a position for an unrelated circuit/service creates a new energy identity even if the rack/panel slot is reused.
- A breaker Equipment ID may be used as the energy identity only while its commissioning semantics guarantee that the Equipment continues to represent the same logical electrical service.

A source identity is provenance/authority input to that state. A source replacement must not silently create a second lifetime counter for the same electrical circuit.

Current authority remains:

`accepted V/I -> Site Mapper power -> Site Mapper energy`

Raw Acrel/device `P/EP` remains audit evidence only until a separate certification explicitly changes authority.

### 5.2 Canonical logical state

The implementation must expose the following logical state even if the physical schema is later split across more than one table:

- `energy_identity_id` — stable canonical metering-continuity identity;
- `baseline_status` — at least `NEW`, `BASELINE_PENDING`, `CERTIFIED`, or `RECONCILIATION_REQUIRED` during migration/recovery;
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

The current integration-gap baseline is 120 seconds. It becomes a **source/authority profile value**, not an assumption that every source samples every 120 seconds.

For every production source that is expected to accumulate Energy, the certified profile must prove:

`max_integration_gap_seconds >= certified maximum expected inter-arrival interval including approved jitter`

or the profile must explicitly declare Energy integration unavailable/degraded.

The current field BFDB contract states a nominal 5-minute publisher cadence, so the legacy 120-second default is **not sufficient to certify field Energy** for that profile. The exact production gap is not guessed here; it must be set from the commissioned cadence/jitter profile and validated by P11 before read-primary/ACTIVE certification.

### 5.4 Atomicity, capture and idempotent projection

One source event may advance one canonical energy identity at most once.

Site Mapper must **not** assume a distributed transaction exists between MongoDB durable SOURCE CAPTURE and PostgreSQL/Timescale canonical state.

For a source whose durable capture and canonical state share PostgreSQL transaction boundaries (for example the existing atomic SNMP batch path where applicable), the implementation should commit RAW evidence, P1 transition and P2 Current State in one serialized database transaction.

For profiled production MQTT, the durable source ACK boundary currently exists before downstream PostgreSQL projection. The required hardening pattern is therefore:

```text
MQTT packet
-> durable SOURCE CAPTURE commit in Mongo
   + enqueue canonical projection work in the SAME Mongo transaction
-> transport ACK may complete
-> projection worker delivers at-least-once
-> PostgreSQL canonical transaction:
     dedupe by stable capture/event identity
     persist canonical RAW/history
     classify P1 transition
     persist accepted delta when eligible
     update P1 lifetime/anchor
     update P2 Current State
     advance canonical projection cursor
   COMMIT
-> mark/delete projection work only after PostgreSQL commit
```

A crash after SOURCE CAPTURE but before PostgreSQL commit leaves durable projection work pending. A retry applies the event exactly once. A crash after PostgreSQL commit but before queue acknowledgement causes an idempotent replay, not a second energy interval.

The existing industrial Mongo -> Timescale durable outbox is a repository pattern that may be reused/extended, but P1/P2 breaker projection must have its own explicit work identity and completion semantics; current industrial-signal delivery alone does not prove P1/P2 delivery.

Normal P1/P2 correctness therefore requires stable capture/event identity, durable projection backlog/cursor, idempotent PostgreSQL transition, ordered progression per energy identity, retry until canonical commit or explicit terminal reconciliation, and operational alarms on projection lag/failure.

P5 cannot certify a range and P6 cannot retire its canonical RAW while canonical projection work for that range/source remains pending or ambiguous.

Existing SNMP behavior remains a useful pattern for replay/conflict/out-of-order serialization, but the cross-store MQTT path must be implemented as durable outbox + idempotent projection rather than pretending Mongo and PostgreSQL share one transaction.

### 5.5 Transition state machine

| Event / condition | Accepted energy delta | Lifetime action | Next anchor / state | Required evidence |
| --- | --- | --- | --- | --- |
| First valid sample on a genuinely new commissioned identity | none | initialize approved baseline | set time + power | commissioning/baseline |
| Normal consecutive valid sample, `0 < dt <= max_gap` | trapezoidal delta | add exactly once | current time + power | accepted interval |
| Exact duplicate already committed | none | no change | no change | duplicate/no-op |
| Same logical event identity but different payload | none | no change | no change | conflict/tamper alarm |
| Out-of-order sample older than progression cursor | none | no change | no change | out-of-order evidence |
| Gap larger than `max_gap` | none | carry lifetime; arithmetic increment is 0 | current valid sample becomes new anchor | gap/coverage loss |
| Missing/invalid V or I | none | carry lifetime; arithmetic increment is 0 | invalidate power anchor | invalid/coverage loss |
| Explicit numeric V=0 or I=0, otherwise valid | valid interval; numeric delta may be 0 | advance normally | current power may be 0 | valid zero |
| Calibration version changes | none across boundary | carry lifetime | current calibrated sample becomes new anchor | calibration-boundary event |
| Source replacement for same circuit | none across boundary | carry lifetime | new epoch + new source anchor | source-change event |
| Authority rule changes | none across boundary | carry lifetime | new epoch + new authority anchor | authority-change event |
| Process restart with durable state present | none by restart itself | restore exact lifetime | restore durable anchor/state | restart recovery |
| Durable state missing for a previously commissioned identity | none | **do not assume zero** | reconciliation required | degraded/repair event |
| Future authoritative physical meter resets/rolls over | no negative accepted delta | carry logical lifetime through offset/epoch | new meter epoch | meter reset/rollover evidence |
| Manual reconciliation | explicit adjustment, not a normal accepted interval | auditable correction | state per approved repair | before/after/reason/actor/evidence |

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

The interval crossing the gap contributes **no accepted energy delta**.

Canonical interval representation is `NULL`/absent/not-accepted (exact physical encoding is schema design), while the arithmetic increment to lifetime is zero.

This is deliberately different from an accepted valid interval whose measured/integrated delta is numerically `0 kWh`. The gap means **unknown/uncovered**, not "the load consumed zero".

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

## 6. P2 — Current State independent from History

**P2 status:** planned/frozen for implementation design. No code or schema change is authorized by this section alone.

P2 removes the remaining operational dependency between "what is true now" and retained time-series history.

### 6.1 Existing coupling to remove

Current `main` already separates LIVE delivery from historian writes:

```text
accepted sample
├-> in-process TelemetryHub / LIVE / SSE
└-> historian / Timescale
```

and the Modbus sidecar keeps its own ephemeral latest-state map.

However, two important restart/reconstruction paths still depend on retained historical rows:

- `TelemetryHub.latestByEntity` is in-memory only and is empty after process restart until state is repopulated;
- `query_latest_entity_samples()` reconstructs latest entity packets from `telemetry_entity_samples` and currently searches only rows from the last 7 days;
- QDF and Metasys/Eltek projections call `queryLatestEntities()`, which currently resolves through that historical table.

Therefore historical retention cannot safely prune `telemetry_entity_samples` until P2 introduces a durable current-state boundary.

### 6.2 Target separation

After P2, Site Mapper has three different persistence/read concerns:

```text
                    ACCEPTED CANONICAL TELEMETRY
                              |
              +---------------+---------------+
              |               |               |
              v               v               v
       DURABLE CURRENT     ENERGY STATE     HISTORY
          STATE             / LIFETIME      / RAW
              |               |               |
              +-------+-------+               |
                      |                       |
                      v                       v
               RUNTIME LATEST          ROLLUPS / COLD
                      |
          +-----------+-----------+
          |           |           |
          v           v           v
          UI         SSE       MODBUS
                               / METASYS
```

**Current State is not History.**

Deleting historical RAW must never delete the only copy of the current operational state.

### 6.3 Persistence boundary

Durable Current State belongs in the telemetry persistence boundary, using ordinary PostgreSQL state storage rather than a Timescale time-series/hypertable retention surface.

Rationale:

- cardinality is bounded by commissioned telemetry identities/signals, not by time;
- Current State needs UPDATE/UPSERT semantics, not append-only time-series semantics;
- it must not be touched by chunk retention;
- it must survive application and Modbus process restarts;
- it must remain operational even when all eligible historical RAW chunks are removed.

MongoDB remains topology/application-structure authority. It is not promoted to canonical telemetry-state storage by this hardening.

Exact SQL table names/types remain implementation details, but Current State MUST be physically excluded from the RAW retirement policy.

### 6.4 Canonical state grain

The primary durable grain is a canonical telemetry identity with per-metric freshness, not merely "the last packet".

Logical identity dimensions:

- canonical target identity: Device / Equipment / AccessPort as already commissioned;
- canonical breaker/circuit identity where the packet contains breaker telemetry;
- source identity and binding provenance;
- metric identity.

A single incoming packet may update only some metrics. Missing metrics do not erase previously accepted independent metrics.

The durable current representation must therefore preserve per-metric observation metadata.

### 6.5 Minimum durable Current State

For every canonical current metric, preserve logically:

- target type;
- target ID;
- breaker/circuit ID where applicable;
- source identity;
- binding/source-point provenance;
- metric key;
- canonical value;
- canonical unit;
- quality/state;
- observed timestamp;
- received timestamp;
- event/message identity where available;
- calibration version where applicable;
- authority version;
- energy epoch/version for Energy;
- last update timestamp.

For electrical breaker state the materialized current view must be able to expose coherently:

- `voltage_v`;
- `current_a`;
- `power_w`;
- `energy_lifetime_kwh`;
- state/quality;
- individual metric timestamps;
- source/provenance.

A stored current metric may additionally preserve `last_good_value` for diagnostics, but an invalid/newer observation must never allow an old numeric value to masquerade as currently VALID.

### 6.6 Update semantics

Current State follows **newest accepted metric wins**, with metric-level monotonicity.

For each metric:

```text
incoming absent
-> keep current metric unchanged

incoming valid and newer
-> replace current value + metadata

incoming valid and same committed event
-> idempotent no-op

incoming older
-> retain current state; evidence may remain historical only

incoming explicitly invalid/newer
-> update current quality/availability
-> do not present the previous numeric value as VALID
```

A partial packet is a patch, not a replacement of the full entity state.

This preserves the existing `TelemetryHub` behavior where voltage/current/power/energy can have independent latest timestamps.

### 6.7 Current State and P1 energy

P1 Energy State and P2 Current State have different ownership but must agree.

P1 owns:

- integration anchor;
- lifetime progression;
- energy epoch;
- coverage/integrated intervals;
- authority continuity.

P2 exposes the latest operational Energy value to consumers.

For Energy:

`P2.energy_lifetime_kwh == P1.canonical energy_lifetime_kwh`

P2 must never independently integrate, increment or reconstruct Energy from a chart/history query.

During P5 migration, an existing identity may legitimately be `BASELINE_PENDING` while post-`T0` native deltas are already being captured. In that state P2 may publish V/I/P normally, but Energy is unavailable/reconciliation-required and MUST NOT be exposed as `0 kWh`. Energy becomes current-readable only after P1 baseline certification atomically combines the approved baseline with all post-`T0` accepted deltas.

An atomic or transactionally ordered projection must prevent Current State from publishing a lifetime value that was not committed by P1.

### 6.8 Runtime cache

`TelemetryHub` remains useful as the fast in-process cache/subscription surface.

After P2 its role becomes:

`Durable Current State -> hydrated runtime cache -> LIVE consumers`

not:

`runtime memory = only current truth`

The in-memory Hub is disposable and reconstructible.

It may continue to merge partial telemetry exactly as today, but its merge rules must match the durable Current State contract so restart does not produce different values from uninterrupted runtime.

### 6.9 Startup / restart hydration

On application startup, before declaring telemetry recovery complete:

1. load durable Current State for active commissioned telemetry identities;
2. hydrate the runtime `TelemetryHub`;
3. restore P1 canonical energy state/lifetime;
4. evaluate freshness using the original metric timestamps;
5. expose the recovered state to UI/SSE;
6. republish/refresh the Modbus projection from recovered canonical state;
7. then continue normal live updates.

Restart does **not** refresh timestamps.

Example:

```text
last valid current = 10:00
process restarts   = 10:30
```

The restored measurement remains observed at 10:00 and therefore may be STALE/OFFLINE under its existing freshness contract. It does not become VALID merely because the application restarted.

### 6.10 Read-time freshness

Current State persists the last accepted observation and its intrinsic quality.

STALE/OFFLINE age is evaluated against the stored observation/receive timestamps and the applicable freshness profile.

No periodic database rewrite is required simply to change a value from VALID to STALE.

This prevents write amplification and preserves the real observation time.

### 6.11 Invalid, missing and stale are distinct

P2 freezes these semantics:

- **missing/unobserved:** no accepted value has ever existed;
- **invalid:** a newer observation exists but cannot be used as a valid measurement;
- **stale:** a previously valid value exists but is too old for LIVE use;
- **offline:** source/device freshness rules classify the publisher unavailable;
- **valid zero:** an explicit accepted zero measurement;
- **valid:** accepted and within freshness limits.

No state may silently collapse missing/invalid/stale into numeric zero.

The existing Modbus `MODBUS_MISSING_POLICY=zero` remains a wire-compatibility behavior only. A Modbus zero produced by that compatibility policy is not written back into Current State and never becomes canonical truth.

### 6.12 Parent totals and projections

Durable Current State is stored primarily at canonical source/circuit identity.

Panel / Frame / Shelf / Chassis / QDF totals are derived from unique current child states according to the P0 aggregation contract.

Parent totals may be cached/materialized for performance, but they are projections and never become a second electrical source of truth.

This avoids:

- double counting the same breaker shown in multiple diagrams;
- parent/child divergence;
- duplicated lifetime counters;
- topology-driven rewrites of source measurements.

### 6.13 Topology changes

Current State follows stable canonical telemetry/equipment identity, not a UI path string.

If an existing breaker is moved from B3 to B4 without changing its canonical equipment identity:

- its current electrical state remains the same;
- its new current parent projection uses B4;
- historical B3 membership remains historical.

If hardware is replaced with a genuinely new canonical equipment identity:

- the old Current State is retired/tombstoned from ACTIVE projection;
- it is not silently reassigned;
- P1 determines whether Energy lifetime continuity is carried through an explicit source/identity reconciliation.

### 6.14 Decommissioning

Removing an identity from ACTIVE topology does not make its last state eligible for RAW-style retention deletion.

The durable state is marked retired/tombstoned or otherwise excluded from active reads while preserving provenance long enough for audit/reconciliation policy.

A new unrelated identity must never inherit a retired row merely because it occupies the same panel position.

### 6.15 Failure isolation and durability

Historical persistence failure and Current State persistence failure are different faults.

Required behavior:

- history failure does not rewrite Current State;
- Current State failure does not fabricate success by reading an old history row;
- Modbus failure does not mutate Current State;
- UI/SSE failure does not mutate Current State;
- Storage Guardian never attempts to free capacity by deleting Current State.

For profiled MQTT sources, the durable SOURCE CAPTURE boundary remains the transport ACK guarantee. P1/P2 canonical projection must be fed by the durable projection outbox/cursor defined in P1, so a crash between capture ACK and PostgreSQL commit leaves replayable work rather than silently losing Current/Lifetime progression. Normal Current State reads must not scan time-series history to reconstruct ordinary current truth.

For SNMP, where the telemetry store already commits a batch transactionally, implementation should update Current State within the same serialized canonical commit whenever practical.

### 6.16 Current-State API contract

Existing callers should not need to know whether the backing source changed.

The logical capability remains:

`queryLatestEntities(targetIds, targetType)`

but after P2 it resolves from Durable Current State, not from `telemetry_entity_samples WHERE received_at >= NOW() - 7 days`.

The compatibility route `/entity-latest` may remain, but its persistence source must change.

A Current State query:

- has no history window;
- never searches backward N days;
- returns the latest canonical state regardless of RAW retention;
- includes original timestamps so callers can evaluate freshness;
- fails closed when no canonical state exists.

### 6.17 Modbus / Metasys

The frozen Modbus wire contract does not change.

The Modbus sidecar may remain an ephemeral in-memory projection, because P2 makes it reconstructible from durable canonical Current State.

After a Modbus sidecar restart:

```text
Durable Current State
-> application/projection refresh
-> ModbusLatestState
-> FC04
```

It must not require:

- `telemetry_samples`;
- `telemetry_entity_samples`;
- hourly/daily/monthly rollups;
- Mongo historical telemetry.

Existing staleness and missing policies continue to apply using the preserved original timestamps.

### 6.18 Storage Guardian exclusion

The following are **never RAW-retention candidates**:

- Durable Current State;
- P1 Energy State / lifetime;
- energy epoch/reconciliation ledger;
- telemetry bindings/topology authority;
- lifecycle/audit ledger.

The destructive eligibility set is limited to explicitly classified historical RAW chunks after their permanent representations are verified.

### 6.19 Migration / backfill for Current State

Before any RAW deletion is enabled:

1. create the empty durable Current State projection;
2. for each commissioned identity, select the newest canonical evidence from existing retained history/current runtime;
3. merge per metric using the same P2 monotonic rules;
4. attach calibration/authority/energy epoch metadata;
5. reconcile P2 Energy with P1 lifetime;
6. mark identity as `CURRENT_STATE_READY`;
7. hydrate runtime from the new durable state;
8. compare old and new LIVE/Modbus results;
9. only then switch `queryLatestEntities` to the new source.

No historical row is deleted during this migration.

### 6.20 P2 acceptance scenarios

P2 is implementation-ready only if these scenarios have deterministic expected outcomes:

1. **Normal live update:** Current State and runtime cache converge on the same canonical values.
2. **Partial packet:** omitted metrics retain their previous independent current values.
3. **Older packet:** cannot roll a current metric backward.
4. **Explicit invalid:** old value is not exposed as currently VALID.
5. **Valid zero:** remains zero and VALID while fresh.
6. **Application restart:** current values reappear without querying RAW history.
7. **Restart after long outage:** values recover with original timestamps and correctly appear STALE/OFFLINE.
8. **Modbus restart:** FC04 projection can be rebuilt from Current State without historical queries.
9. **Delete all eligible RAW history:** LIVE state and P1 lifetime are unchanged.
10. **Delete `telemetry_entity_samples` older than the retention boundary:** `queryLatestEntities` remains functional from Current State.
11. **Historical database unavailable:** already-persisted Current State remains readable; history endpoints may fail independently.
12. **Current State store unavailable:** system reports explicit degraded/current-state fault; it does not silently substitute old historical rows as authoritative current truth.
13. **Breaker moved B3 -> B4:** current measurement follows the stable breaker identity while old history remains attributed to B3.
14. **Breaker replacement:** new identity does not inherit old Current State implicitly.
15. **Energy check:** P2 Energy exactly reflects committed P1 lifetime; it never integrates independently.
16. **Storage pressure:** Guardian cannot select Current State tables for destructive cleanup.

### 6.21 P2 frozen invariants

1. Current operational truth is durable and bounded by identity cardinality, not time-series length.
2. Current State is not stored only in process memory.
3. Current State is not reconstructed by a normal read from historical RAW.
4. Runtime cache is reconstructible and non-authoritative.
5. Per-metric timestamps survive partial updates and restarts.
6. An older observation cannot roll back a newer current metric.
7. Missing/invalid/stale/offline/zero are different states.
8. Parent aggregates are projections of unique canonical child state.
9. P2 does not integrate Energy; P1 owns lifetime.
10. Modbus is reconstructible from Current State and never requires historical retention.
11. Storage Guardian cannot delete Current State.
12. Topology path changes do not rewrite canonical current identity.
13. Restart does not make an old measurement fresh.
14. Existing `queryLatestEntities` callers may retain their interface while the backing source migrates away from history.
15. After P2 certification, retention of historical RAW is no longer a prerequisite for LIVE/UI/Modbus correctness.

## 7. P3 — Historical Rollup Contract

**P3 status:** planned/frozen for implementation design. No code or schema change is authorized by this section alone.

P3 defines the permanent historical knowledge that survives after RAW telemetry is retired. Its purpose is not merely to reduce row count; it must preserve enough electrical, statistical, quality and topology information that old periods remain operationally useful and mathematically composable.

### 7.1 Existing historical behavior to replace carefully

Current `main` has two historical patterns:

- generic BFDB history buckets each point and then uses `AVG(voltage_v)`, `AVG(current_a)`, `AVG(power_w)`, `AVG(energy_kwh)`;
- SNMP feed history already computes trapezoidal interval energy plus `covered_seconds`, sample count and paired-sample count.

The generic `AVG(energy_kwh)` semantic cannot represent canonical lifetime or period consumption after P1.

The current composition history also chooses the latest breaker sample inside a bucket and then reuses the LIVE hierarchy projection. That behavior remains useful for a "state snapshot" view, but it is not sufficient as the only permanent statistical history because it loses min/max/variance and intra-bucket energy.

P3 therefore introduces a permanent statistical/energy rollup contract without removing compatibility APIs during migration.

### 7.2 Storage tiers

The target historical tiers are:

```text
RAW / HOT
  highest retained fidelity
  finite and storage-pressure managed
        |
        v
HOURLY / WARM
  permanent canonical historical baseline
        |
        v
DAILY / WARM
  permanent merge of hourly state
        |
        v
MONTHLY / WARM
  permanent merge of daily/hourly state
```

Separately permanent and outside this chain:

- P1 Energy State / lifetime / epochs;
- P2 Durable Current State;
- audit/reconciliation ledgers;
- topology/binding authority.

**HOURLY is the minimum permanent historical replacement for RAW.**

Daily and monthly exist for long-range query efficiency and reporting, but they must be exactly reproducible from permanent lower-tier rollups.

### 7.3 Canonical rollup grain

The primary rollup grain is:

`time bucket + canonical electrical identity + historical provenance segment`

A provenance segment includes enough dimensions to prevent incompatible observations from being merged silently:

- canonical breaker/circuit/AccessPort identity;
- source identity;
- device ID;
- shelf ID where applicable;
- frame ID where applicable;
- panel ID where applicable;
- raw/source point identity where applicable;
- calibration version;
- authority version;
- energy epoch/version;
- topology/membership identity as observed at that time.

A breaker moved from B3 to B4 inside the same hour therefore produces separate provenance segments for that hour. A later parent query can attribute each segment to the historically correct parent.

Rollups are **not** duplicated for every diagram or every generic parent object. Parent history is normally derived from unique canonical child rollups using P0 aggregation semantics.

### 7.4 Canonical bucket clock

Canonical persistence timestamps remain UTC.

Permanent rollup buckets are aligned in UTC:

- hourly: UTC hour;
- daily: UTC day;
- monthly: UTC calendar month.

This prevents host-local-time and daylight-saving changes from mutating historical bucket identity.

UI/API presentation may convert timestamps to the configured site/operator timezone.

If a future reporting requirement needs a different local business-calendar boundary, that is a query/reporting projection from permanent hourly data; it does not rewrite the canonical UTC rollups.

### 7.5 V/I/P mergeable statistical state

A rollup must never depend on `AVG(AVG(...))`.

For each of Voltage, Current and Power, the logical permanent state retains enough information to merge lower buckets exactly:

- `first_value`;
- `first_at`;
- `last_value`;
- `last_at`;
- `min_value`;
- `max_value`;
- `valid_count`;
- `sum_value`;
- a mergeable second statistical moment (`sum_squares`, Welford/Chan `M2`, or an equivalent numerically stable representation);
- quality distribution/counters;
- provenance/derivation counters where needed.

From that state the query layer can derive:

- sample-weighted average;
- standard deviation;
- first/last;
- min/max.

The exact physical formula/state representation is selected during schema design, but it MUST support mathematically correct hourly -> daily -> monthly merging.

A parent or higher-tier bucket cannot be produced by averaging child averages unless they have exactly equal valid counts and the contract explicitly proves equivalence.

### 7.6 Counts and quality

Each metric/bucket must distinguish at least:

- observations/events considered;
- metric-present count;
- valid count;
- estimated/partial quality count where the existing metric quality provides those states;
- gap/coverage information where temporal continuity matters.

Existing metric qualities `GOOD`, `ESTIMATED`, and `PARTIAL` must remain attributable instead of disappearing into one average.

When a source has a certified expected cadence, rollups may additionally retain:

- expected sample count;
- missing sample count;
- coverage ratio.

When expected cadence is unknown, the system must not invent an expected count.

Historical quality is a statement about evidence completeness, not LIVE staleness. A 2025 bucket is not "STALE" merely because it is old.

### 7.7 Energy rollup state

Energy is rolled up from **accepted P1 integration intervals/deltas**, never by averaging lifetime values.

For each canonical energy identity/provenance segment, retain logically:

- `lifetime_start_kwh` — first canonical lifetime boundary in the bucket/segment;
- `lifetime_end_kwh` — last canonical lifetime boundary in the bucket/segment;
- `energy_delta_kwh` — sum of accepted consumption intervals allocated to the bucket;
- `reconciliation_adjustment_kwh` — explicit audited lifetime adjustment applied in the bucket, normally zero;
- `covered_seconds` — duration represented by accepted integration intervals;
- `integrated_intervals`;
- `gap_intervals`;
- epoch/authority version;
- quality/coverage metadata.

For normal continuous operation:

```text
lifetime_end
=
lifetime_start
+ energy_delta
+ reconciliation_adjustment
```

subject to segment/bucket boundaries.

A gap contributes **no accepted interval delta** and is recorded as lost/unknown coverage. Lifetime arithmetic advances by zero for that unaccepted interval, but this is never semantically interpreted as measured `0 kWh` consumption.

### 7.8 Energy interval allocation at bucket boundaries

An accepted P1 interval may cross a rollup boundary.

Example:

```text
10:59:30  P1
11:00:30  P2
```

The full trapezoidal interval must **not** be assigned arbitrarily to 10:00 or 11:00.

The interval is deterministically split at the exact bucket boundary using the same linear-power assumption already implied by trapezoidal integration.

Conceptually:

```text
10:59:30 -------- 11:00:00 -------- 11:00:30
       part A          |                part B
                       boundary
```

`part A + part B = original accepted interval delta`

within numeric tolerance.

This rule is necessary so:

- hourly energy sums exactly to daily/monthly energy;
- arbitrary historical ranges do not shift one polling interval across the requested boundary;
- RAW retirement does not change period totals.

Implementation therefore must retain or atomically project enough accepted-interval evidence to perform deterministic boundary splitting.

### 7.9 First/last semantics

`first` and `last` are ordered by canonical observation/integration time, not by insertion order or database row ID.

When merging hourly -> daily -> monthly:

- first = value with the earliest `first_at`;
- last = value with the latest `last_at`;
- min = minimum of child minima;
- max = maximum of child maxima;
- counts = sum of child counts;
- statistical moments = merge, not average;
- energy delta = sum of child energy deltas;
- covered seconds = sum of child covered seconds;
- reconciliation adjustments = sum of child adjustments.

### 7.10 Hourly as permanent historical truth

Once an hourly bucket/provenance segment is frozen, it becomes the permanent minimum-resolution truth for that historical period after RAW deletion.

Hourly must preserve enough information to answer, after RAW removal:

- what was the first/last V/I/P value in the hour;
- minimum and maximum;
- average;
- variation/standard deviation;
- how many valid observations existed;
- evidence quality;
- how much energy was accepted during the hour;
- how much of the hour was actually covered by accepted integration;
- which breaker/source/topology/calibration/epoch produced it.

What is intentionally lost after RAW retirement is the exact sub-hour sequence, unless COLD archive is available.

### 7.11 Daily and monthly composition

Daily is derived canonically from hourly.

Monthly is derived canonically from daily and/or verified hourly using the same merge algebra.

No tier is allowed to change metric semantics.

Therefore:

```text
SUM(hourly.energy_delta_kwh for UTC day)
=
daily.energy_delta_kwh

SUM(daily.energy_delta_kwh for UTC month)
=
monthly.energy_delta_kwh
```

within defined numeric tolerance.

And for sample statistics:

```text
daily.avg
!= AVG(hourly.avg)     // forbidden shortcut

daily.avg
= merged hourly sum / merged hourly valid_count
```

The same principle applies to standard deviation using mergeable statistical moments.

### 7.12 Topology history

The existing RAW breaker history already captures physical identifiers such as shelf/frame/panel/breaker IDs. P3 preserves those historical dimensions into the rollup.

Historical parent attribution must use the dimensions captured in the rollup period, not today's topology path.

If a breaker changes membership during a bucket:

- the bucket is split by provenance/topology segment;
- each segment contributes to the correct historical parent;
- later UI aggregation may visually combine segments only when doing so does not destroy historical attribution.

Names/labels may be resolved from historical metadata where available, but stable IDs remain the aggregation key.

### 7.13 Contract-specific cross-source aggregates

Generic Panel/Frame/Shelf/Chassis totals should remain derivable from canonical child rollups.

However, an existing certified contract such as QDF E1 has eligibility rules that depend on simultaneous evidence across multiple feeds:

- inventory completeness;
- expected feed presence;
- matched sample counts;
- matched coverage;
- timestamp alignment.

Those exact cross-feed eligibility facts may not be reconstructible later from independent per-feed summary statistics after RAW is deleted.

Therefore P3 permits a **contract-specific certified aggregate rollup** for such cases.

For QDF E1, the permanent rollup may retain a verified QDF-total energy bucket containing:

- accepted total energy delta;
- expected feed count;
- contributing feed count;
- alignment/eligibility result;
- covered seconds;
- bucket quality;
- contract/profile version.

This materialized aggregate is a certified projection/evidence artifact, not a second source of breaker truth.

### 7.14 Open, finalized and frozen rollups

Each rollup bucket/segment has lifecycle:

```text
OPEN
  -> FINALIZED
  -> FROZEN
```

**OPEN**

- may receive normal late-arriving canonical evidence inside the configured lateness window;
- may be recomputed while RAW is still authoritative/available.

**FINALIZED**

- normal lateness window has closed;
- integrity checks have passed;
- bucket is stable for downstream daily/monthly composition;
- controlled rebuild is still possible while underlying evidence remains retained.

**FROZEN**

- bucket is the permanent surviving representation for that period;
- automatic refresh from RAW is disabled;
- destructive RAW retirement may proceed when the full retention gate is satisfied;
- later corrections require explicit reconciliation/revision, not silent refresh.

The allowed lateness/finalization window is source/profile configuration, not a universal hard-coded duration.

### 7.15 Late evidence after freeze

An observation that arrives after the affected rollup period is FROZEN:

- is not silently merged into the frozen historical truth;
- is retained as late/reconciliation evidence if policy allows;
- creates an operator/audit-visible correction requirement;
- may produce a versioned rollup revision only through explicit reconciliation.

This prevents an old year from changing silently after its RAW evidence has already been retired/exported.

### 7.16 Rollup revision/provenance

Permanent rollups need provenance sufficient to audit how they were produced.

Logical metadata includes:

- rollup schema/version;
- bucket resolution;
- bucket start/end;
- source/provenance segment;
- source watermark/input range;
- revision;
- lifecycle state;
- finalized/frozen timestamp;
- creation/update timestamp;
- reconciliation reference when revised.

A revision never silently overwrites audit history without trace.

### 7.17 RAW retirement dependency

RAW is not deletable merely because an hourly row exists.

For a historical range to become RAW-retirement eligible:

1. all relevant canonical identities/segments have permanent hourly coverage or explicit no-data/gap evidence;
2. hourly statistical/energy integrity checks pass;
3. P1 lifetime reconciliation for the range is consistent;
4. contract-specific cross-source aggregates required for certified behavior are preserved;
5. required archive policy is satisfied;
6. the hourly range is FROZEN;
7. daily rollup is present or reproducible from permanent hourly;
8. monthly rollup may remain OPEN for the current calendar month because it is reproducible from permanent daily/hourly.

Thus RAW retirement does **not** need to wait until the end of a month, but it can never outrun the permanent hourly truth.

### 7.18 Rollup integrity checks

Before a bucket/range is frozen, validate at least:

- first/last timestamps lie inside the segment/bucket;
- `min <= avg <= max` where valid count > 0;
- valid counts and quality counts are internally consistent;
- statistical moments are finite;
- energy delta is non-negative under the current authority contract;
- covered seconds are non-negative and do not exceed the mathematically possible covered duration for the segment;
- lifetime start/end reconcile with delta + explicit adjustments within tolerance;
- hourly -> daily energy sums reconcile;
- daily -> monthly energy sums reconcile when the month is closed;
- topology/provenance dimensions are not ambiguous;
- no canonical identity is double-counted inside a parent aggregate.

Failure leaves the range non-FROZEN and non-deletable.

### 7.19 Query semantics after RAW deletion

After RAW deletion, a historical query must be able to distinguish:

```text
resolution = HOURLY
sourceTier = WARM
rawAvailable = false
```

from a recent raw query.

The system must never fabricate sub-hour points by interpolation solely to make an old chart look smoother.

For an old day whose RAW has been retired, 24 hourly points (or the actual available hourly provenance segments merged for presentation) are legitimate. Reconstructing 288 fake five-minute points is not.

### 7.20 Migration/backfill strategy

P3 migration is non-destructive:

1. backfill HOURLY from retained RAW;
2. independently compute selected validation periods directly from RAW;
3. derive DAILY from HOURLY;
4. derive MONTHLY from DAILY/HOURLY;
5. compare direct-vs-composed statistics and energy;
6. create contract-specific QDF aggregate rollups where required;
7. mark verified historical watermarks;
8. only after P1/P2/P3 reconciliation may ranges advance toward FROZEN.

Existing APIs continue reading the old path during shadow comparison until P4 switches query routing.

### 7.21 P3 acceptance scenarios

P3 is implementation-ready only if these scenarios have deterministic expected outcomes:

1. **Stable signal:** constant V/I/P produces identical min/max/avg and near-zero variance.
2. **Variable signal:** two buckets with equal average but different variation remain distinguishable by min/max/stddev.
3. **Unequal sample counts:** daily average is weighted by valid counts, not AVG(hourly average).
4. **Boundary energy interval:** an interval crossing 11:00 is split; both hourly pieces sum to the original P1 delta.
5. **Gap:** energy coverage records the gap and does not report missing consumption as zero.
6. **Calibration boundary:** rollup retains separate provenance segments and never merges incompatible calibration evidence silently.
7. **Topology move:** one hour containing B3 -> B4 preserves both historical parent segments.
8. **Source/epoch change:** lifetime continuity is preserved while provenance remains separated.
9. **Manual reconciliation:** adjustment is explicit and lifetime start/end remain explainable.
10. **Hourly -> daily:** statistics and energy reconcile exactly within numeric tolerance.
11. **Daily -> monthly:** closed-month statistics and energy reconcile.
12. **QDF E1:** certified cross-feed eligibility/total remains reproducible after underlying RAW deletion.
13. **RAW deleted:** old V/I/P min/max/avg/stddev and energy delta remain queryable.
14. **No RAW:** system does not invent five-minute historical detail.
15. **Late-after-freeze:** frozen bucket is not silently rewritten.
16. **Parent aggregation:** same breaker displayed in several diagrams contributes once.
17. **Current month:** old eligible RAW may be retired before monthly closure because permanent hourly/daily remain sufficient.

### 7.22 P3 frozen invariants

1. HOURLY is permanent and is the minimum historical replacement for RAW.
2. Daily/monthly are composable from permanent lower-tier state.
3. No `AVG(AVG(...))` shortcut is permitted for unequal sample populations.
4. Energy is SUM of accepted interval deltas, never AVG of lifetime.
5. Energy intervals crossing bucket boundaries are split deterministically.
6. Missing/gap coverage is preserved and never converted into zero consumption.
7. Historical topology/provenance is frozen with the observation period.
8. Calibration/source/authority/epoch boundaries are not silently merged.
9. Permanent rollups retain enough merge state to compute avg/stddev correctly.
10. Contract-specific multi-feed eligibility may be materialized when it cannot be reconstructed from independent child summaries.
11. A frozen period cannot be silently mutated by late data.
12. RAW cannot be retired until permanent hourly truth for the same range is verified and frozen.
13. Historical resolution may decrease; electrical knowledge and quality evidence remain.
14. Old charts must expose their actual resolution/tier rather than fabricate detail.
15. P3 rollups do not replace P1 lifetime or P2 Current State.

## 8. P4 — Historical Query Contract

**P4 status:** planned/frozen for implementation design. No code or schema change is authorized by this section alone.

P4 introduces one historical query-routing contract above RAW/HOURLY/DAILY/MONTHLY. UI and application projections ask for historical semantics and time range; they do not choose physical Timescale tables.

### 8.1 Existing API compatibility

Current public/application surfaces include at least:

- `GET /api/telemetry/history`;
- `GET /api/telemetry/composition-history`;
- `GET /api/telemetry/snmp/feeds/history`;
- `GET /api/telemetry/snmp/feeds/trends`;
- telemetry-store `/history`, `/entity-history`, and `/snmp-feed-series`.

Current accepted windows are:

- `24h`;
- `7d`;
- `15d`;
- `1M` (current contract means 30 days).

P4 does not require a flag-day API replacement.

Existing routes remain compatibility facades while their backing implementation migrates to the canonical Historical Query Router.

New capabilities are additive:

- `1Y`;
- explicit `from/to`;
- explicit/auto resolution;
- tier/resolution/coverage metadata;
- P3 statistical and energy semantics.

No existing field is silently redefined from AVG to TOTAL, lifetime to period consumption, or vice versa.

### 8.2 Three independent concepts

P4 freezes the distinction between:

**Requested range**

The time period requested by the caller.

**Physical source tier**

Where surviving evidence is read:

- RAW;
- HOURLY;
- DAILY;
- MONTHLY.

**Response resolution**

The bucket interval returned to the caller.

These are independent.

Example:

```text
requested range   = 7 days
source tiers      = HOURLY + recent RAW
response resolution = 1 hour
```

The recent RAW segment is aggregated to the same 1-hour response grid; the API does not emit a dense five-minute tail after a sparse hourly prefix unless a specialized diagnostic caller explicitly requests segmented resolution.

### 8.3 Canonical internal request

The canonical router accepts the logical equivalent of:

```text
scope/identity
metrics
from
to
resolution = AUTO | RAW | HOURLY | DAILY | MONTHLY
aggregation contract
historical topology mode
```

`from` is inclusive and `to` is exclusive:

`[from, to)`

All canonical request times are timezone-aware instants and normalized to UTC.

Preset `window` is convenience syntax translated into `from/to` by the API boundary.

### 8.4 Preset windows

Compatibility aliases remain:

| Window | Range semantic | Default target response |
| --- | --- | --- |
| `24h` | previous 24 hours | 5-minute when full RAW supports it; otherwise HOURLY |
| `7d` | previous 7 days | HOURLY |
| `15d` | previous 15 days | HOURLY |
| `1M` | previous 30 days | HOURLY when within response budget; otherwise DAILY |
| `1Y` | previous 365 days | DAILY |

The `1M` legacy alias remains 30 days; it is not silently changed to "current calendar month".

For arbitrary multi-year `from/to`, AUTO chooses the finest permanent resolution that fits the configured response-point budget.

The current implementation already uses a 1000-row ceiling in several history queries. P4 preserves approximately this order of magnitude as the default response budget, but the exact configurable ceiling belongs to implementation/configuration rather than electrical semantics.

### 8.5 Resolution selection

AUTO resolution follows these rules in order:

1. identify the entire requested range;
2. determine the finest **verified surviving** historical representation available for every portion of that range;
3. choose one common response resolution for the series;
4. keep the result within the response-point budget;
5. never choose a response resolution finer than surviving evidence;
6. never fabricate intermediate points.

Typical outcomes:

```text
24h entirely inside RAW
-> 5m response

24h crosses into RAW-retired history
-> 1h response for the entire series

7d
-> 1h

1Y
-> 1d

2 years
-> 1d if within budget

larger multi-year range
-> monthly when daily would exceed budget
```

A caller may explicitly request a coarser available resolution.

A caller requesting a finer resolution than surviving evidence receives an explicit "resolution unavailable/degraded" outcome; the server does not synthesize fake detail.

### 8.6 Resolution is not source tier

A 1-hour response point may be produced from:

- one frozen HOURLY row;
- a finalized HOURLY row;
- an on-demand merge of RAW inside an OPEN hour.

Likewise a 1-day response may come from:

- DAILY;
- a merge of HOURLY;
- RAW only when required during migration/open periods.

Therefore every response exposes both:

- `resolution`;
- `tiersUsed` / source-tier metadata.

### 8.7 Tier authority by bucket lifecycle

For a requested output bucket, source selection prefers the most canonical verified representation for that resolution:

**HOURLY response**

- FROZEN/FINALIZED HOURLY when available;
- otherwise verified OPEN HOURLY or on-demand RAW aggregation;
- never DAILY/MONTHLY expanded into fake hourly points.

**DAILY response**

- FROZEN/FINALIZED DAILY when available;
- otherwise merge permanent HOURLY;
- otherwise RAW aggregation only during migration/open-period fallback.

**MONTHLY response**

- FROZEN/FINALIZED MONTHLY when available;
- otherwise merge DAILY/HOURLY;
- never expand monthly into daily/hourly points.

When RAW and a FROZEN rollup both exist for the same old period, the FROZEN rollup is the normal historical representation. RAW remains evidence until retention removes it; it is not a second set of points returned to the caller.

### 8.8 Coverage map / watermarks

The router must not discover availability by blindly scanning every tier.

It requires explicit lifecycle/coverage metadata describing, per canonical dataset/provenance family:

- RAW available ranges;
- HOURLY finalized/frozen watermark/ranges;
- DAILY finalized/frozen ranges;
- MONTHLY finalized/frozen ranges;
- known no-data/gap periods;
- backfill/reconciliation status.

P5 will populate these watermarks during migration.

Storage Guardian updates lifecycle metadata when RAW is retired, but historical query results remain stable because the permanent tier was already frozen.

### 8.9 Cross-tier query planning

A request may span periods physically backed by different tiers.

The router:

1. partitions the requested range by verified source availability;
2. selects one effective response resolution;
3. reads each partition from the best legal source;
4. normalizes all partitions to the same UTC bucket grid;
5. merges them in time order;
6. removes overlap deterministically;
7. preserves explicit gaps;
8. returns tier-segment metadata.

Example:

```text
2026-11-24 ---------------------- 2026-12-01
        frozen hourly        open/raw
               \              /
                \            /
                 1h response
```

No seam may create:

- a missing hour;
- the same hour twice;
- an energy double count;
- a topology attribution change.

### 8.10 Bucket identity and overlap

Canonical bucket identity is:

`resolution + UTC bucket_start + canonical/provenance identity`

Bucket ranges are half-open:

`[bucket_start, bucket_end)`

At a tier seam, one canonical response bucket may have one authoritative result only.

If two candidate sources overlap, lifecycle/tier authority selects one; values are never averaged merely because both exist.

### 8.11 Arbitrary `from/to` and partial boundary buckets

Arbitrary ranges may begin or end inside a permanent coarse bucket.

Example:

```text
requested: 10:15 -> 12:45
available: hourly only
```

After RAW deletion, Site Mapper cannot truthfully invent the 10:15-11:00 or 12:00-12:45 sub-hour distribution from a 1-hour aggregate.

Therefore P4 freezes:

- response points always declare their real `bucketStart` and `bucketEnd`;
- overlapping coarse buckets may be returned for chart context;
- full-bucket energy is never falsely labelled as exact energy for only the partial requested overlap;
- response metadata declares whether the requested boundaries are exact at the available resolution;
- exact range summaries exclude ambiguous partial coarse buckets unless finer surviving evidence can compute them exactly;
- callers requiring exact boundary totals may request an exact mode/resolution and receive an explicit unavailable result when the required fidelity no longer exists.

No uniform-within-hour or linear interpolation is used to invent historical consumption after RAW retirement.

### 8.12 Canonical response metadata

The historical query result must expose metadata equivalent to:

```text
requestedFrom
requestedTo
effectiveFrom
effectiveTo
requestedResolution
effectiveResolution
tiersUsed
schemaVersion
exactRange
degradedResolution
rawAvailable
coverage
gapCount
partialBoundaryBuckets
```

Exact JSON naming is finalized during API implementation, but these semantics are mandatory.

For multi-tier results, include segment metadata such as:

```text
[from, to, tier, lifecycle, resolution]
```

so diagnostics/UAT can prove which representation served each period.

### 8.13 Canonical V/I/P point semantics

P3 statistical state is exposed explicitly.

For Voltage, Current and Power a canonical historical point can expose:

- first;
- last;
- min;
- max;
- avg;
- stddev;
- valid count;
- total/metric-present count;
- quality distribution;
- coverage metadata where meaningful.

The simplified existing fields `voltageV`, `currentA`, and `powerW` may remain in compatibility responses as their currently documented representative/average values, but new canonical consumers must use fields whose aggregation semantics are explicit.

No route may silently turn an existing AVG field into TOTAL.

### 8.14 Canonical Energy point semantics

Historical Energy has two distinct views:

**Consumption / period view — default historical chart**

- `energyDeltaKwh`;
- coverage;
- integrated interval count;
- gap count;
- quality.

**Lifetime view — optional**

- `lifetimeStartKwh`;
- `lifetimeEndKwh`;
- epoch/authority metadata.

The default historical Energy chart is period consumption, because lifetime is monotonically increasing and obscures interval behavior.

Compatibility field `energyKwh` must be migrated with explicit semantics; it cannot remain an ambiguous AVG of accumulated values.

### 8.15 Aggregated scopes

Historical query routing operates first on canonical identities and P3 rollups.

Panel / Frame / Shelf / Chassis / QDF projections apply P0 semantics after retrieval:

- Voltage: coherent/explicit representative rule;
- Current TOTAL: sum unique compatible children;
- Current AVG: separately labelled;
- Power TOTAL: sum unique children;
- Power AVG: separately labelled;
- Energy: sum unique accepted child deltas/lifetimes according to requested view.

The same canonical breaker cannot contribute twice because it appears in multiple visual structures.

Historical parent membership comes from the rollup provenance segment, not current topology.

### 8.16 QDF/SNMP certified contracts

`/api/telemetry/snmp/feeds/trends` currently derives certified QDF totals from per-feed historical series.

After P3/P4:

- recent/open periods may continue to project from canonical feed history;
- frozen old periods may use the P3 contract-specific certified QDF aggregate rollup;
- the API shape and certified semantic labels remain stable;
- the router never reconstructs an old certified total from insufficient coarse feed summaries when the original cross-feed eligibility evidence is no longer available.

The query plan exposes whether a QDF point came from live-composed evidence or a frozen certified aggregate.

### 8.17 Composition-history migration

Current `composition-history` fetches each breaker history independently, buckets samples, selects the latest reading in each bucket, then reuses the LIVE hierarchy projection.

P4 preserves that route during migration but changes its eventual source:

```text
old:
telemetry_entity_samples -> latest raw sample per app bucket -> LIVE projection

target:
Historical Query Router -> canonical breaker rollups -> historical hierarchy projection
```

A "snapshot/last-value" composition view may still use P3 `last` values.

A statistical history view must use P3 statistical fields instead of pretending one last sample represents the whole bucket.

### 8.18 Error and degradation semantics

The router distinguishes:

- `NO_DATA` — no historical evidence exists for the requested identity/range;
- `PARTIAL_COVERAGE` — some periods are known gaps;
- `RESOLUTION_UNAVAILABLE` — caller asked for finer detail than survives;
- `HISTORY_NOT_READY` — migration/backfill watermark has not certified the required period;
- `HISTORY_STORE_UNAVAILABLE` — persistence/service fault;
- `AMBIGUOUS_IDENTITY` — source/topology resolution cannot be proven;
- `CONTRACT_EVIDENCE_UNAVAILABLE` — certified aggregate cannot be truthfully reconstructed.

Partial coverage is not returned as a successful "all zeros" series.

### 8.19 Point limits and pagination

Historical queries must have bounded cost.

The router enforces:

- a configurable maximum point budget per series;
- a maximum identities/scope size;
- deterministic ordering;
- pagination/cursoring or forced coarser resolution when a diagnostic request exceeds safe bounds.

AUTO resolution should normally avoid pagination for chart use by choosing a suitable coarser bucket.

Explicit high-fidelity diagnostic queries may paginate rather than silently decimate.

### 8.20 No automatic COLD query in normal UI

Normal history routing uses online tiers only:

- RAW;
- HOURLY;
- DAILY;
- MONTHLY.

COLD archive is not silently rehydrated because a user zoomed into an old period.

If exact sub-hour detail has been archived but removed from online RAW, normal UI reports the available online resolution. COLD retrieval is an explicit administrative/export/rehydration workflow.

### 8.21 Cache semantics

Frozen historical results are immutable by normal ingestion and may be cacheable with strong version/watermark keys.

OPEN/recent history remains dynamic and must not be cached as if immutable.

Existing `no-store` route behavior may remain initially; P4 only permits safe optimization later once frozen lifecycle/version metadata is part of the cache key.

### 8.22 Compatibility migration order

Historical API migration follows:

1. implement router against existing RAW only;
2. prove router reproduces current compatibility responses;
3. add HOURLY read path;
4. add DAILY/MONTHLY read paths;
5. expose response metadata in additive form;
6. enable `1Y` and `from/to`;
7. switch old periods to frozen rollups in SHADOW comparison;
8. compare old RAW-backed vs rollup-backed outputs;
9. migrate composition and QDF certified projections;
10. only after certification allow Storage Guardian to remove corresponding RAW.

No endpoint is switched to a lower-fidelity source before its consumer can understand/report the effective resolution.

### 8.23 P4 acceptance scenarios

P4 is implementation-ready only if these scenarios have deterministic expected outcomes:

1. **24h all RAW:** returns fine-grained response and declares RAW/fine resolution.
2. **24h partly RAW-retired:** returns one consistent HOURLY response, not mixed 5m/1h density.
3. **7d crossing RAW/HOURLY seam:** no missing or duplicate hour.
4. **1M:** chooses hourly when allowed by point budget, otherwise daily and reports degradation.
5. **1Y:** returns daily without requiring RAW.
6. **Multi-year:** AUTO selects finest resolution within point budget.
7. **Explicit too-fine request:** returns resolution-unavailable/degraded result; no fake points.
8. **Custom aligned from/to:** exact range is true when evidence supports the boundaries.
9. **Custom unaligned old hourly range:** partial boundaries are explicit; energy summary does not claim false precision.
10. **Tier overlap:** frozen rollup wins according to lifecycle policy; bucket is returned once.
11. **Known historical gap:** remains a gap, not zero.
12. **Old RAW deleted:** same hourly/daily historical knowledge remains queryable.
13. **Lifetime vs consumption:** Energy view semantics are explicit and not interchangeable.
14. **Topology move:** query over the move attributes child data to the historical parent segments.
15. **QDF E1 frozen period:** certified total remains available after feed RAW deletion.
16. **Composition history:** canonical rollup source does not double-count a breaker.
17. **COLD exists:** normal UI does not silently rehydrate it.
18. **Migration period not certified:** router reports HISTORY_NOT_READY rather than returning misleading partial truth.
19. **Compatibility window:** existing `24h/7d/15d/1M` caller remains functional.
20. **Raw retirement event:** the same query before and after RAW deletion returns equivalent results at the permanent effective resolution.

### 8.24 P4 frozen invariants

1. UI/application callers never select physical historical tables.
2. Requested range, source tier and response resolution are distinct concepts.
3. One normal series uses one effective response resolution.
4. The router never returns finer detail than surviving evidence.
5. No points are fabricated by interpolation merely to smooth charts.
6. Tier seams cannot create gaps, duplicates or energy double count.
7. Bucket ranges are UTC half-open intervals.
8. P3 frozen rollups are authoritative for retired historical periods.
9. Energy consumption and lifetime are explicit separate views.
10. Old historical queries expose actual tier/resolution/coverage metadata.
11. Exact sub-bucket totals are not invented when only coarse history survives.
12. Historical parent attribution uses historical provenance, not current topology.
13. Certified QDF aggregates are used when coarse child summaries cannot reconstruct original eligibility.
14. Compatibility APIs migrate behind the router; no flag-day endpoint replacement is required.
15. COLD archive is never an implicit normal-query dependency.
16. A query before and after eligible RAW retirement is semantically equivalent at the permanent supported resolution.

## 9. P5 — Backfill and Migration

**P5 status:** planned/frozen for implementation design. No code or schema change is authorized by this section alone.

P5 defines how an existing Site Mapper installation is moved from the current RAW/history-dependent telemetry model to the P1/P2/P3/P4 model without deleting, rewriting or silently reinterpreting existing evidence.

The migration is **additive, resumable, idempotent, shadow-validated and non-destructive**.

### 9.1 Existing evidence sources

Current `main` contains multiple telemetry/evidence stores with different semantics. They must not be treated as interchangeable.

**`telemetry_samples`**

- Timescale hypertable;
- normalized breaker-level V/I/P/E numeric rows;
- historical shelf/frame/panel/breaker/raw-point identifiers;
- message ID when present;
- calibrated effective current plus raw current/factor/version for rows written after calibration support was introduced;
- numeric `energy_kwh` does **not** itself retain the `origin/formula` provenance tag.

**`telemetry_entity_samples`**

- Timescale hypertable containing complete `TelemetrySample` JSON;
- retains target/source/binding identity;
- can retain derived metric metadata such as:
  - `origin=DERIVED`;
  - `formula=TRAPEZOIDAL_DC_POWER`;
  - `temporalScope=SITE_MAPPER_ACCUMULATED`;
- therefore is an important provenance source when certifying legacy BFDB lifetime baselines.

**SNMP durability state**

- `snmp_source_progress`;
- `snmp_ingest_batches`;
- `snmp_feed_energy_state`.

These ordinary PostgreSQL tables already provide monotonic batch evidence and a durable SNMP feed accumulator.

**`industrial_observations`**

- append-only Timescale industrial signal evidence;
- separate industrial/RFP projection history;
- currently has no automatic deletion policy.

**Mongo/topology/bindings**

- current topology and binding authority;
- not a substitute for historical topology already captured in telemetry evidence.

P5 inventories all of these before choosing a backfill source for each target contract.

### 9.2 Historical evidence is not silently corrected

Backfill must reproduce and explain what Site Mapper historically accepted.

It must **not**:

- apply today's calibration factor retroactively to old observations;
- replace historical source identity with today's source;
- use today's topology to rewrite old panel/frame membership;
- convert raw device `P/EP` into canonical power/energy merely because the values exist;
- assume every old numeric `energy_kwh` was certified Site Mapper-derived;
- hide legacy accumulator resets by pretending the old counter was monotonic;
- fill data gaps with zero or interpolation beyond the certified integration rules.

Where old evidence is insufficient to prove a semantic claim, the migration marks that period/identity as legacy-partial/unreconciled instead of inventing certainty.

### 9.3 Migration run identity and control ledger

Every migration execution has a durable `migration_run_id`.

Logical run metadata includes:

- migration/schema version;
- started/completed timestamps;
- code/release identifier;
- source inventory snapshot;
- cutover watermark `T0`;
- per-dataset/per-identity cursor;
- rows scanned;
- rows accepted;
- rows rejected;
- source/target checksums or deterministic digests where practical;
- reconciliation status;
- error/retry history;
- operator/automation identity;
- final certification status.

A rerun resumes from recorded checkpoints and must not duplicate Current State, energy deltas or rollups.

### 9.4 Cutover watermark T0

Before historical backfill begins, establish one durable UTC cutover watermark:

`T0`

The migration divides time into:

```text
historical backfill domain       live/new-model domain
[oldest retained evidence, T0)   [T0, +infinity)
```

At/after `T0`, accepted telemetry is projected to the new P1/P2/P3 structures in SHADOW/dual-write mode while legacy paths continue operating.

Backfill processes only evidence strictly before `T0`.

This prevents a moving historical target and makes overlap/reconciliation deterministic.

### 9.5 Migration operating modes

The implementation uses staged modes:

```text
LEGACY_ONLY
-> DUAL_WRITE_SHADOW
-> NEW_READ_SHADOW
-> NEW_READ_PRIMARY
-> RETENTION_ELIGIBLE
```

**LEGACY_ONLY**

Current production behavior before hardening deployment.

**DUAL_WRITE_SHADOW**

Existing writes continue. New Current State, Energy State and rollup structures are also populated, but current public reads remain legacy.

**NEW_READ_SHADOW**

Both old and new query paths execute for selected requests/ranges; differences are recorded. Legacy remains user-facing.

**NEW_READ_PRIMARY**

P2/P4 become primary read paths. Legacy historical storage remains intact and available for rollback.

**RETENTION_ELIGIBLE**

Only after migration/UAT certification may P6/P7/P8 permit destructive RAW retirement.

Entering NEW_READ_PRIMARY does not itself delete anything.

### 9.6 Phase M0 — Preflight inventory

Before schema population:

1. enumerate Timescale/PostgreSQL telemetry tables and their time ranges;
2. count rows/chunks per dataset;
3. identify earliest/latest timestamp per source/target;
4. inventory distinct source identities, breaker IDs, AccessPorts and bindings;
5. inventory calibration versions/factors present in historical rows;
6. inventory message-ID coverage and duplicate/conflict characteristics;
7. inventory existing SNMP energy-state rows;
8. identify historical gaps and suspicious timestamp discontinuities;
9. identify monotonic decreases/resets in existing accumulated energy;
10. identify periods whose provenance cannot prove Site Mapper-derived P/E;
11. inventory SOURCE CAPTURE retention/TTL policy, earliest `expiresAt`, current Mongo capture size and whether full-envelope archive is REQUIRED;
12. inventory durable canonical-projection backlog/cursor state for profiled MQTT sources;
13. record disk usage before migration;
14. estimate temporary headroom required for target tables/indexes/backfill.

If available headroom is insufficient to hold both legacy RAW and the new permanent structures during migration, migration stops before writing target data. P5 never solves low disk by prematurely deleting source evidence.

### 9.7 Phase M1 — Additive target structures

Create the new target structures without replacing existing tables:

- P1 canonical Energy State / epochs / reconciliation ledger;
- P2 Durable Current State;
- P3 HOURLY permanent rollups;
- P3 DAILY permanent rollups;
- P3 MONTHLY permanent rollups;
- rollup lifecycle/watermark metadata;
- migration/reconciliation ledgers;
- optional contract-specific certified QDF aggregate rollups.

No existing column/table is dropped or repurposed.

Existing APIs continue using their current source during this phase.

### 9.8 Phase M2 — Enable dual-write for new data

At `T0`:

- legacy CANONICAL RAW/history writes continue;
- SOURCE CAPTURE continues under its existing durable capture path;
- each profiled MQTT capture also leaves durable canonical-projection work until P1/P2 PostgreSQL commit succeeds;
- P1 canonical energy progression is written in shadow;
- P2 Current State is written in shadow;
- current/open P3 hourly state is maintained;
- migration metadata records `T0`.

For an existing identity whose historical lifetime baseline is not yet certified at `T0`, P1 enters `BASELINE_PENDING` rather than zero. Post-`T0` valid intervals are captured as a native delta-since-T0 segment with full anchors/provenance, but no canonical lifetime value is published to P2/Modbus until the historical baseline is certified.

Once the baseline-at-T0 is proven, P1 atomically promotes:

`canonical_lifetime = certified_baseline_at_T0 + all accepted post-T0 native deltas`

without replaying or double-integrating those post-`T0` events.

New writes use the P0/P1/P2 semantics immediately, but Energy read-primary eligibility remains blocked while required identities are `BASELINE_PENDING` or have undelivered canonical-projection work.

No historical row before `T0` is mutated to make it look as if the new semantics had always existed.

This creates a clean semantic boundary:

- pre-`T0`: legacy evidence reconstructed with explicit provenance;
- post-`T0`: native hardening model.

### 9.9 Phase M3 — Canonical identity map

Before backfilling values, resolve a deterministic historical identity map.

For each evidence stream, establish:

- canonical breaker/circuit/AccessPort identity;
- source identity;
- source point/raw point;
- target binding where provable;
- historical device/shelf/frame/panel membership captured in the row/sample;
- calibration version if known;
- legacy authority/provenance classification.

Identity resolution must fail closed on ambiguity.

A current Mongo topology match may help validate an identity, but it cannot overwrite historical IDs stored in the telemetry row.

Backfill output is never grouped only by panel position or human-readable label.

### 9.10 Phase M4 — Establish P1 Energy baseline and T0 bridge

Energy baseline reconstruction uses an evidence hierarchy.

#### Tier A — already durable certified state

For SNMP/Eltek, existing `snmp_feed_energy_state` is the first baseline candidate because it is already a durable Site Mapper-derived accumulator.

It is cross-checked against retained SNMP V/I history before promotion to the new P1 state.

#### Tier B — explicit Site Mapper-derived entity evidence

For BFDB/MQTT, `telemetry_entity_samples` values explicitly carrying the approved derived formula/provenance are valid baseline evidence.

The latest candidate is not accepted merely because it has the largest numeric `energyKwh`; identity, formula, chronology and continuity are validated.

#### Tier C — reconstruction from retained accepted power/V-I evidence

Where durable/explicit accumulated state is incomplete, P5 may reconstruct accepted energy from retained canonical measurements using the historical rule applicable to that period:

- use recorded historical effective values;
- use the historical real integration clock;
- respect the applicable historical maximum gap/profile;
- do not bridge invalid/missing evidence;
- do not retroactively apply new calibration;
- preserve known source/calibration discontinuities.

Reconstruction uses stored historical `power_w` when its canonical provenance is established; otherwise it may derive power from historically recorded coherent V/I under the certified contract.

#### Tier D — insufficient evidence

If none of the above can establish a trustworthy baseline:

- do not start at silent zero for an existing circuit;
- keep `baseline_status=RECONCILIATION_REQUIRED`;
- preserve post-`T0` accepted deltas separately;
- preserve usable historical rollups that can still be proven;
- require explicit repair/baseline approval before that identity is certified for lifetime continuity.

For a `BASELINE_PENDING` identity, M4 must prove that every post-`T0` native transition is present exactly once before calculating the promoted lifetime. Any canonical projection backlog/ambiguity blocks promotion.

### 9.11 Phase M5 — Seed P2 Durable Current State

Current State is seeded from the newest canonical evidence at or before `T0`, then naturally advanced by dual-write/projection data after `T0`.

Per identity/metric:

1. collect the newest accepted candidate from canonical retained evidence;
2. compare timestamps/provenance;
3. merge metrics independently according to P2 rules;
4. retain original observed/received timestamps;
5. retain calibration/provenance metadata;
6. expose Energy only when P1 baseline status is `CERTIFIED`; otherwise expose Energy as unavailable/reconciliation-required, never numeric zero;
7. apply all newer post-`T0` canonical projection events idempotently;
8. mark the identity `CURRENT_STATE_READY` only when required current metrics and applicable P1 Energy state are coherent.

The seed must not refresh timestamps.

If a latest value is 30 minutes old at migration time, it remains 30 minutes old and may correctly evaluate as STALE/OFFLINE.

### 9.12 Legacy energy reset detection

The pre-hardening BFDB accumulator was process-memory based and recovered from recent historian evidence. Therefore P5 must explicitly search for legacy lifetime discontinuities.

Signals include:

- accumulated energy decreasing materially;
- energy returning near zero after a runtime/history gap;
- source identity changing while circuit identity remains stable;
- absence of derived-state provenance across a restart boundary.

A detected legacy reset is **not** interpreted as negative consumption.

Migration records a legacy continuity segment/epoch.

Where retained V/I/P evidence permits deterministic re-integration, P5 can reconstruct a continuous Site Mapper lifetime across the reset while retaining an audit reference to the old visible counter.

Where evidence does not permit reconstruction, the continuity gap remains explicit and certification is withheld.

### 9.13 Calibration handling during backfill

Historical calibration is preserved as recorded.

For rows that contain:

- `raw_current_a`;
- `current_calibration_factor`;
- `current_calibration_version`;

P5 carries those values/version into provenance and P3 segment boundaries.

For older rows without calibration metadata:

- the stored operational current/power is treated as the historical accepted value;
- provenance is marked as legacy calibration unknown where necessary;
- today's configured calibration is never applied retroactively.

If a calibration change can be identified inside retained history, the P3 rollup is segmented at that boundary.

P1's new "do not integrate across calibration change" rule applies natively after `T0`. P5 does not silently rewrite an old accepted interval merely to make legacy history look like the new rule.

Any retroactive recalibration is a separate explicit reconciliation project.

### 9.14 Phase M6 — HOURLY backfill

HOURLY is backfilled from oldest retained canonical evidence toward `T0`.

Processing unit:

`bounded time chunk + canonical identity/provenance segment`

For each chunk:

1. read source evidence in deterministic order;
2. deduplicate according to historical identity/event keys available;
3. classify provenance/quality;
4. compute P3 mergeable V/I/P statistics;
5. compute/split accepted energy intervals at UTC hour boundaries;
6. preserve historical topology/calibration/authority segmentation;
7. produce contract-specific certified aggregates where required;
8. persist hourly rows idempotently;
9. run integrity checks;
10. mark the chunk/range VERIFIED or record its exception.

Backfill is resumable at chunk boundaries.

One bad identity/range must not force previously verified ranges to be recomputed from scratch.

### 9.15 Phase M7 — DAILY and MONTHLY backfill

DAILY is generated from verified HOURLY state only.

MONTHLY is generated from verified DAILY/HOURLY state.

This is deliberate:

```text
RAW
 -> canonical HOURLY
 -> DAILY
 -> MONTHLY
```

not three independent aggregation implementations against RAW.

Selected validation ranges are also calculated directly from RAW and compared to the composed results to prove the merge algebra.

The canonical permanent chain remains lower-tier compositional.

### 9.16 Historical no-data and gap ledger

Backfill must distinguish:

- period with no commissioned identity;
- commissioned identity but no received observation;
- invalid/unusable observations;
- coverage gap;
- migration ambiguity;
- source outage;
- legacy evidence unavailable.

A missing hourly row alone is insufficient to explain which case occurred.

The migration lifecycle metadata records known no-data/gap spans so P4 and P6 can distinguish "verified absence" from "backfill not completed".

### 9.17 Backfill ordering and live-ingest priority

Backfill always yields to live ingestion.

Rules:

- bounded batches/chunks;
- bounded DB transactions;
- no full-history table lock;
- configurable concurrency;
- rate/IO throttling;
- pause capability;
- automatic resume from watermark;
- WAL/temp-space monitoring;
- maintenance headroom preserved.

If live telemetry latency or PostgreSQL health degrades, backfill pauses before live ingestion is compromised.

### 9.18 Shadow reconciliation

For each certified sample range, compare legacy and new representations.

Required comparison classes include:

**Current State**

- latest V/I/P;
- Energy baseline/lifetime;
- timestamps;
- quality/provenance.

**V/I/P history**

- first/last;
- min/max;
- weighted average;
- standard deviation where direct RAW calculation is available;
- counts.

**Energy**

- reconstructed accepted delta;
- legacy Site Mapper accumulated change where comparable;
- covered seconds;
- gap intervals;
- lifetime endpoint.

**Hierarchy**

- breaker membership;
- Panel/Frame/Shelf/Chassis/QDF totals according to P0.

**Certified QDF**

- E1 eligibility;
- contributing feeds;
- total energy;
- alignment/coverage.

Differences are classified, not merely logged as "mismatch".

Example classes:

- expected semantic change;
- legacy bug/ambiguity;
- numeric tolerance only;
- missing provenance;
- unrecoverable evidence;
- migration defect.

### 9.19 Numeric tolerance policy

Migration never hides arbitrary differences behind one loose percentage.

Each metric/operation gets an explicit tolerance class:

- identity/count/topology/event membership: exact;
- integer counters: exact;
- timestamps/bucket boundaries: exact unless the existing contract defines an alignment tolerance;
- Float64 arithmetic: small absolute + relative numeric tolerance;
- composed energy: tolerance derived from Float64 summation, not a business-percentage allowance;
- Modbus FLOAT32 comparison: evaluated separately at the wire boundary.

Tolerance values are implementation/UAT constants and are recorded in the migration report.

A result outside tolerance prevents certification of that range.

### 9.20 Historical watermark states

Per dataset/range, migration state progresses:

```text
UNSCANNED
-> SCANNED
-> BACKFILLED
-> RECONCILED
-> VERIFIED
-> FROZEN
```

Exceptions use explicit states such as:

- `PARTIAL`;
- `AMBIGUOUS`;
- `RECONCILIATION_REQUIRED`;
- `FAILED`.

Only `VERIFIED` ranges may advance to `FROZEN`.

Only `FROZEN` ranges can later become candidates for RAW retirement under P6/P8.

### 9.21 Query-router shadow migration

P4 is introduced first against RAW-only semantics, then compared against the current endpoints.

As P5 verifies permanent tiers:

1. P4 reads RAW and permanent rollup in parallel for selected ranges;
2. responses are compared at the same effective resolution;
3. mismatches are recorded against `migration_run_id`;
4. certified ranges become eligible for rollup-primary reads;
5. public compatibility endpoints remain unchanged externally.

The key certification condition is:

```text
same query
same permanent resolution
legacy RAW path ~= new rollup path
```

within the metric-specific contract/tolerance.

### 9.22 Read cutover

Read cutover occurs only after:

- P1 Energy State is certified for required identities;
- P2 Current State is ready;
- required HOURLY ranges are VERIFIED;
- DAILY/MONTHLY composition is reconciled;
- P4 shadow comparison passes;
- QDF certified contracts pass;
- UI/Modbus/Metasys validation passes for current-state consumers.

Then:

`NEW_READ_PRIMARY`

becomes active.

Legacy RAW/history is still retained.

This creates a deliberate soak/rollback period before any destructive retention.

### 9.23 Rollback

Before P6 destructive retention begins, rollback is straightforward because legacy evidence remains intact.

Rollback means:

- stop/pause new read-primary routing;
- return public reads to legacy paths;
- keep new structures for diagnosis or clear/rebuild them by migration run;
- do not rewrite source evidence;
- do not reset P1 lifetime silently.

Rollback is a routing/migration-state operation, not a destructive database restore.

Once RAW chunks have been deleted under P6, rollback cannot promise restoration of deleted detail unless a verified COLD archive exists. Therefore destructive retention is explicitly outside the migration rollback window.

### 9.24 No destructive action during P5

P5 itself may:

- create new structures;
- add indexes required by the migration;
- insert/update new state/rollups;
- scan and compare legacy data;
- mark lifecycle/watermarks;
- freeze verified permanent rollups.

P5 may **not**:

- drop RAW chunks;
- enable automatic retention;
- truncate legacy tables;
- delete `telemetry_samples`;
- delete `telemetry_entity_samples`;
- delete `industrial_observations`;
- replace source evidence with compacted data.

Destructive lifecycle begins only under separately approved P6/P7/P8 gates.

### 9.25 Migration completion artifact

A completed migration produces a machine-readable and operator-readable certification report containing at least:

- migration run ID;
- T0;
- source row/time-range inventory;
- target row/range inventory;
- Current State identities ready/partial/failed;
- Energy identities certified/reconciliation-required;
- hourly/daily/monthly verified ranges;
- known gaps;
- calibration/source/epoch boundaries;
- QDF contract results;
- reconciliation/tolerance results;
- unresolved exceptions;
- disk usage before/after migration;
- rollback status;
- earliest RAW-retirement-eligible watermark.

Migration is not "complete" merely because backfill jobs finished.

It is complete only when required ranges/identities are certified or explicitly accepted as exceptions.

### 9.26 P5 acceptance scenarios

P5 is implementation-ready only if these scenarios have deterministic expected outcomes:

1. **Live ingest during backfill:** new telemetry continues without duplicate or lost Current/Energy state.
2. **Backfill restart:** migration resumes from durable watermark without duplicating rollups.
3. **Same migration rerun:** target state remains idempotent.
4. **Insufficient disk headroom:** migration refuses to start destructive shortcuts.
5. **Latest-state seed:** timestamps remain original; restart does not make them fresh.
6. **BFDB derived provenance present:** baseline can be promoted only after formula/identity validation.
7. **Numeric energy without provenance:** is not blindly adopted as canonical lifetime.
8. **SNMP durable state:** is cross-validated and promoted without double integration.
9. **Legacy accumulator reset:** detected and segmented/reconstructed; never treated as negative consumption.
10. **Old calibration metadata present:** preserved exactly.
11. **Old calibration metadata absent:** current calibration is not applied retroactively.
12. **Hourly boundary:** energy is split deterministically and reconciles.
13. **Topology move:** historical parent IDs remain unchanged during backfill.
14. **Unknown historical identity:** range stays ambiguous/non-certified.
15. **Daily/monthly:** composed values reconcile with selected direct-RAW validation.
16. **QDF E1:** frozen certified aggregate agrees with historical contract evidence.
17. **P4 shadow:** old/new result at same resolution agrees within explicit tolerance.
18. **Read cutover:** switching to new reads changes no certified operational result unexpectedly.
19. **Rollback before retention:** legacy reads can be restored without data recovery.
20. **P5 completion:** no RAW row has been deleted.

### 9.27 P5 frozen invariants

1. Migration is additive and non-destructive.
2. One durable UTC `T0` separates legacy backfill from native new-model ingestion.
3. Live ingestion has priority over backfill.
4. Backfill is resumable and idempotent.
5. Historical values are preserved as recorded; today's calibration/topology is not projected backward.
6. Numeric legacy energy without provenance is not automatically canonical lifetime.
7. P1 lifetime baseline requires an evidence hierarchy and reconciliation.
8. Legacy accumulator resets/discontinuities are explicit, not hidden.
9. HOURLY is backfilled first and becomes the permanent historical basis.
10. DAILY/MONTHLY are composed from verified lower tiers.
11. Known gaps/absence are recorded explicitly.
12. Every verified range has reconciliation evidence and migration provenance.
13. Public read cutover happens before destructive retention and has a rollback soak period.
14. P5 never deletes RAW.
15. P6/P7/P8 cannot act on a range until P5 has made that range VERIFIED/FROZEN under the required contracts.

## 10. P6 — Storage Guardian

**P6 status:** planned/frozen for implementation design. No code, retention policy or destructive action is authorized by this section alone.

P6 defines the runtime controller that prevents finite storage from exhausting the Site Mapper host while preserving all P0-P5 semantic guarantees.

The Guardian is a **capacity-pressure controller**, not a calendar-age retention job.

### 10.1 Architectural boundary

Storage Guardian is a logically separate runtime component with destructive privileges isolated from normal telemetry ingestion/query code.

Target repository placement:

`infra/storage-guardian/`

Target deployment shape:

```text
TimescaleDB
   ^
   | metadata / approved chunk retirement
   |
Storage Guardian
   |
   +-> filesystem capacity probe
   +-> rollup / lifecycle metadata
   +-> P5 migration watermarks
   +-> P7 archive verification
   +-> audit / alarms
```

The exact implementation language is not frozen by P6.

The destructive control loop must not run inside request handling, UI code, Modbus code or the normal telemetry ingest hot path.

Only one Guardian instance may act destructively for one storage domain at a time. Implementation must use a durable single-leader/lock mechanism before any ACTIVE operation.

### 10.2 Storage domain

The current telemetry deployment uses Docker named volumes, including:

- `site_mapper_timescale_data`;
- `site_mapper_mongo_data`;
- `site_mapper_modbus_registry_data`.

The Guardian's pressure authority is the **physical filesystem/device backing the Timescale data volume**, not PostgreSQL table-size estimates alone.

Why:

- PostgreSQL/WAL/temp files consume disk;
- Mongo and Docker may share the same host filesystem;
- container logs and OS files may consume the same physical device;
- table compression does not equal free filesystem space;
- database-size queries do not prove the host still has safe working headroom.

The Guardian therefore requires an authoritative filesystem-capacity probe for the Timescale storage domain.

A deployment may expose the Timescale volume read-only to the Guardian solely for filesystem statistics, or provide an equivalent host storage probe. The Guardian must never write directly into PostgreSQL data files.

### 10.3 Pressure inputs

Every control cycle records at least:

- filesystem total bytes;
- filesystem used bytes;
- filesystem free/available bytes;
- used percent;
- PostgreSQL/Timescale estimated database bytes;
- WAL/temporary growth indicators where available;
- eligible RAW bytes;
- blocked/non-eligible RAW bytes;
- oldest eligible RAW timestamp;
- newest RAW timestamp;
- current guaranteed RAW horizon;
- recent ingestion growth rate;
- last retirement action;
- current Guardian mode/state.

Filesystem free bytes are authoritative for survival decisions.

Database/table sizes are planning/diagnostic inputs, not the sole trigger.

### 10.4 Threshold model

Guardian uses both **percentage watermarks** and **absolute free-space reserves**.

Logical configuration:

- `LOW_WATER_PERCENT`;
- `HIGH_WATER_PERCENT`;
- `EMERGENCY_WATER_PERCENT`;
- `TARGET_FREE_BYTES`;
- `MIN_FREE_BYTES`;
- `EMERGENCY_MIN_FREE_BYTES`;
- `MIN_RAW_RETENTION_WINDOW`;
- `MAX_CHUNKS_PER_CYCLE`;
- `MAX_RECLAIM_BYTES_PER_CYCLE`;
- `CHECK_INTERVAL`;
- archive policy;
- emergency RAW-window policy.

Required ordering:

```text
LOW_WATER_PERCENT
<
HIGH_WATER_PERCENT
<
EMERGENCY_WATER_PERCENT
```

and:

```text
TARGET_FREE_BYTES
>
MIN_FREE_BYTES
>
EMERGENCY_MIN_FREE_BYTES
```

Exact values are NOT frozen in P6. They are outputs of P10 capacity modeling and field workload measurement.

### 10.5 Effective pressure state

Guardian evaluates both percent-used and absolute free-space constraints.

Conceptual states:

```text
NORMAL
HIGH
EMERGENCY
BLOCKED
PAUSED
```

**NORMAL**

- used percent below HIGH;
- free bytes above MIN;
- no retirement required.

**HIGH**

Triggered when either:

- used percent >= HIGH WATER; or
- free bytes <= MIN FREE.

Guardian may retire normally eligible RAW.

**EMERGENCY**

Triggered when either:

- used percent >= EMERGENCY WATER; or
- free bytes <= EMERGENCY MIN FREE.

Emergency behavior may accelerate retirement and, if explicitly approved, may breach the normal minimum RAW window.

It may NOT breach semantic safety gates.

**BLOCKED**

Storage pressure exists, but no safely eligible RAW can be retired.

This is a critical operational condition, not permission to delete blindly.

**PAUSED**

Manual/operator/system health gate prevents destructive action.

### 10.6 Hysteresis

Guardian never acts as:

`if disk > threshold then delete one row/chunk`.

When HIGH is entered, the controller continues eligible retirement until one of these happens:

- used percent <= LOW WATER **and** free bytes >= TARGET FREE;
- no more eligible candidates exist;
- per-cycle safety limits are reached;
- a health/safety gate fails.

This prevents oscillation around one threshold.

After one bounded cycle, Guardian re-measures storage before continuing.

### 10.7 HIGH-WATER safety formula

HIGH WATER must be chosen so reaching it still leaves enough working room for:

- normal ingestion until the next Guardian cycle;
- WAL;
- PostgreSQL checkpoints/maintenance;
- indexes/temp files;
- rollup finalization;
- archive staging when enabled;
- Docker/OS/log growth;
- unexpected short-term ingest burst.

Therefore:

```text
space remaining at HIGH
>
maintenance reserve
+ worst-case ingestion reserve
+ retirement/archive working reserve
+ safety margin
```

P10 must prove this inequality for the deployment.

A HIGH threshold chosen only because "75% sounds safe" is not acceptable.

### 10.8 Guardian modes

Guardian mode is independent from pressure state.

Modes:

```text
OBSERVE
DRY_RUN
ACTIVE
```

**OBSERVE**

- measure capacity;
- discover candidates;
- evaluate eligibility;
- emit alarms/diagnostics;
- write no archive;
- delete nothing.

**DRY_RUN**

- execute the complete decision path;
- acquire/check control lock;
- calculate candidate order;
- evaluate all P1-P5/P7 gates;
- calculate estimated reclaim;
- produce the exact action plan/audit preview;
- delete nothing.

Dry-run may validate existing archives, but does not create large same-disk archive artifacts merely to simulate ACTIVE behavior.

**ACTIVE**

- may perform approved archive workflow;
- may retire eligible RAW chunks;
- writes immutable audit evidence.

Deployment must progress:

`OBSERVE -> DRY_RUN -> ACTIVE`

through explicit acceptance.

### 10.9 Dataset retention classes

Guardian acts only on an explicit allowlist.

Every historical dataset has one retention class:

- `RAW_RETIRABLE`;
- `RAW_ARCHIVE_REQUIRED`;
- `PERMANENT`;
- `PROTECTED_NO_POLICY`.

Initial target classifications after P1-P5 certification:

**Potentially RAW-retirable**

- `telemetry_samples`;
- `telemetry_entity_samples`;

but only for ranges whose replacement contracts are certified.

**Permanent / never selected**

- P1 canonical energy state;
- P1 epochs/reconciliation;
- P2 Current State;
- P3 HOURLY;
- P3 DAILY;
- P3 MONTHLY;
- P5 migration/watermark ledger;
- retention audit ledger;
- telemetry bindings/topology authority;
- SNMP progression/idempotency state required for ongoing ingestion.

**Protected by default**

- `industrial_observations`.

The repository currently states explicitly that `industrial_observations` has no automatic deletion policy. P6 therefore does not make it eligible until a separate historical/retention contract proves what permanent representation replaces it.

Unknown/new hypertables default to `PROTECTED_NO_POLICY`.

### 10.10 Retention cohort

Retirement eligibility is decided for a time range/cohort, not merely "an old table row".

A logical retention cohort identifies:

- dataset;
- Timescale chunk/range;
- UTC start/end;
- P5 watermark state;
- permanent rollup coverage;
- query-router readiness;
- archive requirement/status;
- legal/operator holds;
- estimated bytes reclaimable.

Where two RAW datasets jointly support one public/certified contract, the cohort readiness model must prove that retiring either one cannot make that contract unreconstructible.

### 10.11 Absolute semantic eligibility gate

A RAW chunk/range is eligible only when ALL required conditions hold:

1. dataset is explicitly allowlisted for retirement;
2. P5 state for the entire range is `FROZEN`;
3. P3 permanent HOURLY representation is verified for the entire range, including explicit known-gap/no-data evidence;
4. P1 lifetime does not depend on that RAW range;
5. P2 Current State does not depend on that RAW range;
6. P4 queries for that range are certified to use permanent tiers;
7. QDF/other contract-specific aggregates required for that range are preserved;
8. required archive policy is satisfied by a P7 `COMMITTED` archive catalog entry, not merely an uploaded/verified-but-uncommitted object;
9. durable canonical-projection backlog for the affected source/range is empty and its cursor is reconciled;
10. no active migration/backfill/reconciliation owns the range;
11. no legal/operator/manual retention hold exists;
12. no unresolved ambiguity/failure watermark exists;
13. the whole physical chunk is eligible; no protected interval shares the same chunk.

If any condition fails:

`NOT ELIGIBLE`

There is no "best effort delete" path around this gate.

### 10.12 Minimum RAW window

Normal HIGH-WATER retirement may select only chunks whose complete range is older than:

`now - MIN_RAW_RETENTION_WINDOW`

The window is a **guaranteed online high-fidelity horizon**, not the primary trigger.

Example semantics:

```text
MIN_RAW_RETENTION_WINDOW = N days

normal HIGH pressure:
chunks newer than N days are protected

disk below HIGH:
RAW may remain much older than N days
```

Thus Site Mapper keeps as much RAW as capacity permits while guaranteeing at least the contracted minimum under normal operation.

### 10.13 Emergency RAW-window breach

At EMERGENCY, the system may need to choose between:

- violating the minimum RAW-resolution guarantee; or
- allowing PostgreSQL/OS storage exhaustion.

P6 freezes the recommended policy:

**system survival wins over the minimum RAW window, but never over semantic preservation.**

Therefore an EMERGENCY candidate may be younger than `MIN_RAW_RETENTION_WINDOW` only if:

- its permanent HOURLY/required rollups are already VERIFIED/FROZEN;
- P1/P2/P4 independence gates already pass;
- required archive policy passes;
- a critical alarm is emitted;
- the guarantee breach is recorded explicitly in the retention audit;
- the candidate remains the oldest safely retireable range.

Emergency may reduce resolution early.

Emergency may **never** destroy the only surviving representation of a period.

A deployment requiring "never breach minimum RAW under any circumstance" may disable emergency-window breach, but P10 must then provision enough storage that host survival is guaranteed by other means.

### 10.14 Chunk-level only

Guardian retires Timescale RAW at chunk/range granularity.

It does not perform high-volume row-by-row `DELETE` to manufacture free space.

Reasons:

- chunk retirement is operationally bounded;
- avoids massive row churn;
- avoids unnecessary vacuum pressure;
- aligns lifecycle with historical time ranges;
- is auditable.

Guardian discovers actual Timescale chunk boundaries at runtime.

It does not assume a one-day, seven-day or any other fixed chunk size.

If one chunk overlaps both an eligible and protected period, the whole chunk remains protected.

Future schema/chunk-interval tuning may improve retention granularity, but Guardian never carves a protected chunk destructively.

### 10.15 Candidate ordering

Normal and emergency retirement use:

`oldest safely eligible first`

Tie-breaking is deterministic.

Guardian does not prioritize a newer large chunk merely because it frees more bytes unless a future explicitly approved policy says otherwise.

This keeps temporal RAW retention intuitive and maximizes the newest high-fidelity horizon.

Retirement-hole rule:

- If the affected P8 implementation relies on one rolling continuous-aggregate refresh frontier, Guardian uses a **contiguous retirement frontier** and MUST NOT leapfrog an older blocked/protected chunk to drop a newer one.
- Non-contiguous CANONICAL RAW retirement is allowed only when P8 proves exact-range freeze/refresh exclusion for those holes.

Thus a manual hold cannot accidentally create a refresh window that spans an already-dropped hole.

### 10.16 Control-loop algorithm

Conceptual ACTIVE cycle:

```text
acquire single Guardian lock
        |
        v
measure filesystem pressure
        |
        +-- NORMAL --> record health / exit
        |
        v
HIGH or EMERGENCY
        |
        v
load retention policy + P5/P3/P4 watermarks
        |
        v
discover physical RAW chunks
        |
        v
build oldest-first eligible candidate list
        |
        +-- none --> BLOCKED + critical alarm
        |
        v
for each bounded candidate:
    revalidate all eligibility gates
    satisfy/verify archive policy if required
    write retirement INTENT
    retire exact approved RAW chunk/range
    verify database/chunk result
    measure filesystem again
    write retirement RESULT
    stop at LOW/TARGET or cycle limits
        |
        v
release lock
```

Eligibility is revalidated immediately before the destructive action; a stale dry-run plan cannot authorize a later deletion by itself.

### 10.17 Two-phase retirement intent

Before a destructive action, Guardian persists a retirement intent containing:

- unique action ID;
- dataset/chunk;
- exact time range;
- eligibility evidence versions;
- rollup/watermark references;
- archive reference where required;
- storage measurement before;
- reason: HIGH or EMERGENCY;
- expected reclaim;
- Guardian version/mode.

After the database operation, the same action receives a result:

- success/failure;
- actual observed chunk state;
- storage measurement after;
- observed reclaimed bytes;
- timestamp/error.

A crash between intent and result is recoverable by inspecting actual chunk existence and reconciling the action ledger.

The operation is never blindly repeated from an unfinished intent.

### 10.18 Archive interaction

P7 defines archive mechanics.

P6 only freezes the decision rule:

- if policy = `ARCHIVE_REQUIRED`, deletion cannot occur until the archive is `COMMITTED` after successful verification;
- if policy = `ARCHIVE_OPTIONAL`, absence of archive does not block retirement after all semantic gates pass;
- if archive target shares the same pressured filesystem, Guardian must account for staging/final archive bytes before starting it;
- Guardian never fills the last free space while trying to create the archive that was supposed to free space.

If required archive cannot be completed safely under current storage pressure:

`BLOCKED_ARCHIVE`

and operator intervention/external capacity is required.

### 10.19 Health gates

Normal ACTIVE retirement requires:

- Timescale/PostgreSQL reachable;
- retention/watermark metadata readable;
- Guardian lock acquired;
- permanent rollup evidence readable;
- archive verification readable when required;
- no active conflicting migration/reconciliation for the range.

If the Guardian cannot prove eligibility, it fails closed.

EMERGENCY does not authorize blind deletion under metadata corruption/unavailability.

A storage emergency with unverifiable eligibility becomes:

`BLOCKED_CRITICAL`

and must trigger the highest operational alarm.

### 10.20 Live-ingestion priority

Guardian work is subordinate to ingest availability.

Controls include:

- bounded number of chunks per cycle;
- bounded reclaim target per cycle;
- pause between actions;
- re-measure pressure after every retirement;
- stop/pause if PostgreSQL health/latency degrades materially;
- no expensive full-table rewrites/vacuum-full as part of Guardian;
- avoid backfill/reconciliation concurrency on the same range.

Guardian frees space; it must not become the cause of ingestion outage.

### 10.21 Manual controls

Operations must be able to:

- globally pause Guardian;
- force mode back to OBSERVE;
- pin/hold a dataset or time range;
- inspect candidate reasons;
- inspect blocked reasons;
- acknowledge emergency-window breaches;
- request a dry-run;
- view the last retirement actions.

Manual "delete this chunk" must still pass the absolute semantic eligibility gate.

Operator intent cannot bypass P1/P2/P3/P4 safety invariants through the normal Guardian interface.

### 10.22 Audit ledger

Every control cycle/action records enough information to prove why data was or was not retired.

Minimum action evidence:

- action/cycle ID;
- Guardian mode/state;
- dataset;
- chunk/range;
- rows/estimated rows where available;
- estimated bytes;
- filesystem total/used/free before;
- filesystem total/used/free after;
- DB size before/after where available;
- HIGH/EMERGENCY trigger reason;
- minimum-RAW-window status;
- P5 freeze/watermark reference;
- P3 rollup reference;
- P4 query-readiness reference;
- archive reference/checksum when applicable;
- hold/block reasons;
- result/error;
- started/completed timestamps.

Audit data itself is PERMANENT and never selected as RAW.

### 10.23 Monitoring and alarms

Guardian must surface at least:

- mode;
- pressure state;
- used percent;
- free bytes;
- distance to HIGH/EMERGENCY;
- current RAW horizon;
- minimum guaranteed RAW horizon;
- eligible RAW bytes;
- blocked RAW bytes;
- oldest eligible timestamp;
- last successful retirement;
- reclaimed bytes last cycle/day;
- last error;
- blocked reason;
- emergency-window breach count;
- archive blockage status.

Alarm classes include:

- approaching HIGH;
- HIGH entered;
- EMERGENCY entered;
- no eligible chunks under pressure;
- archive-required but blocked;
- Guardian unhealthy/not running;
- capacity probe unavailable;
- post-retirement verification failure;
- emergency minimum-window breach.

### 10.24 Guardian availability

Guardian failure must not stop normal telemetry ingestion by itself.

However, prolonged Guardian unavailability while disk usage rises is a capacity risk and must alarm.

Guardian diagnostics require a heartbeat/last-successful-cycle timestamp so "controller dead" is distinguishable from "nothing needed to delete".

### 10.25 Storage-pressure forecast

Guardian may calculate a non-authoritative forecast:

`time_to_high / time_to_emergency`

using recent observed growth.

The forecast is advisory only because ingest rate, WAL and other host writes can change.

Destructive action remains threshold/gate driven, not forecast driven.

Forecasting exists to give operators time to add capacity before EMERGENCY.

### 10.26 Post-retirement verification

After every successful retirement action:

1. confirm the approved physical chunk/range no longer exists in RAW;
2. confirm permanent rollup/lifecycle metadata still exists;
3. execute a bounded P4 historical probe at the permanent supported resolution;
4. confirm P1 lifetime state unchanged;
5. confirm P2 Current State unchanged;
6. record storage measurement after action.

If post-retirement historical/current verification fails:

- stop further retirement immediately;
- enter `PAUSED/CRITICAL`;
- preserve all remaining RAW;
- require operator investigation.

P7 archive, if available, may enable recovery of the retired detail; Guardian does not automatically rehydrate during the same failure loop.

### 10.27 Cross-dataset protection

The same time range may exist in:

- `telemetry_samples`;
- `telemetry_entity_samples`;
- `industrial_observations`;
- certified aggregate tables.

Guardian treats them as separate physical datasets but understands contract dependencies.

Deleting `telemetry_samples` does not imply `telemetry_entity_samples` is automatically safe to delete, or vice versa.

Each dataset/range must have its own replacement/readiness proof.

If a public contract still reads one RAW dataset, that dataset remains protected even if another representation for different semantics exists.

### 10.28 P6 activation gate

Guardian may be deployed in OBSERVE before P5 completion.

Guardian may enter DRY_RUN after candidate/watermark metadata exists.

Guardian may enter ACTIVE only when all are true:

- P1 certified;
- P2 certified;
- P3 permanent rollups active;
- P4 query router primary/certified for candidate ranges;
- P5 migration/read cutover complete for those ranges;
- P7 archive path certified when required;
- P10 thresholds/reserves approved;
- P11 destructive-retention UAT cases passed.

No configuration flag alone can make an uncertified range eligible.

### 10.29 P6 acceptance scenarios

P6 is implementation-ready only if these scenarios have deterministic expected outcomes:

1. **NORMAL:** no destructive action occurs.
2. **HIGH with eligible chunks:** oldest eligible chunks retire until LOW/TARGET or cycle bound.
3. **HIGH with no eligible chunks:** no deletion; BLOCKED alarm.
4. **EMERGENCY with older eligible RAW:** retire oldest safe RAW aggressively within cycle controls.
5. **EMERGENCY inside minimum RAW window:** may breach only the RAW-window guarantee, never semantic survival gates; critical audit/alarm required.
6. **Unfrozen hour:** containing chunk is never eligible.
7. **Chunk partly protected:** whole chunk remains.
8. **Unknown hypertable:** protected by default.
9. **industrial_observations:** remains protected until a separate policy exists.
10. **Archive required/not verified:** deletion blocked.
11. **Archive required on same nearly-full disk:** Guardian refuses unsafe staging.
12. **P1 lifetime dependency:** chunk not eligible.
13. **P2 Current State dependency:** chunk not eligible.
14. **P4 still reading RAW:** chunk not eligible.
15. **QDF contract evidence missing:** affected RAW remains protected.
16. **Manual hold:** candidate excluded.
17. **Two Guardian instances:** only one obtains destructive leadership.
18. **Crash after retirement intent:** next run reconciles actual chunk state before acting.
19. **Storage measurement unavailable:** no destructive action.
20. **Post-retirement probe fails:** further deletion stops immediately.
21. **Live DB health degrades:** Guardian yields/pauses.
22. **Below LOW after action:** loop stops.
23. **Disk remains above HIGH but cycle cap reached:** exits safely and resumes next cycle.
24. **RAW retirement:** Current/Lifetime/Modbus values remain unchanged.
25. **Old historical query after drop:** returns permanent rollup with actual resolution/coverage metadata.

### 10.30 P6 frozen invariants

1. Storage pressure, not age alone, triggers retirement.
2. Filesystem free space is the survival authority; DB size alone is insufficient.
3. LOW < HIGH < EMERGENCY and absolute free-byte reserves are mandatory.
4. Exact thresholds are capacity-model outputs, not arbitrary constants.
5. Guardian acts only on explicitly allowlisted RAW datasets.
6. Unknown datasets and `industrial_observations` are protected by default.
7. Permanent Current/Lifetime/Rollups/Audit data are never retirement candidates.
8. Every retirement range must already be P5 VERIFIED/FROZEN and P4-independent from RAW.
9. Oldest safely eligible RAW retires first.
10. Chunk-level retirement is required; no bulk row-by-row deletion.
11. A partially protected chunk is wholly protected.
12. HIGH retirement respects the guaranteed minimum RAW window.
13. EMERGENCY may breach only the minimum RAW-resolution guarantee when explicitly enabled; it may never destroy the only surviving historical representation.
14. If eligibility cannot be proven, Guardian fails closed.
15. Hysteresis continues retirement toward LOW/TARGET rather than thrashing at HIGH.
16. One destructive Guardian leader exists per storage domain.
17. Every destructive action has before/after audit evidence.
18. Guardian yields to live ingestion.
19. A failed post-retirement validation stops further destructive work.
20. Guardian ACTIVE is impossible before P1-P5/P7/P10/P11 gates are satisfied for the affected ranges.

## 11. P7 — Cold Archive

**P7 status:** planned/frozen for implementation design. No archive backend, export job, credential, dependency or destructive action is authorized by this section alone.

P7 defines an optional full-fidelity COLD evidence layer for RAW telemetry that is retired from online Timescale storage.

COLD is **not** required for normal Site Mapper operation, Current State, Energy Lifetime or historical charts. P1-P4 already preserve those contracts online. COLD exists to retain old high-resolution evidence beyond the online RAW horizon when the deployment/customer policy requires it.

### 11.1 Archive policy classes

Each RAW-retirable dataset receives one explicit archive policy:

- `NONE` — permanent P3 rollups are sufficient; RAW may retire after all other P6 gates pass;
- `OPTIONAL` — archive is desirable, but inability to create it does not block RAW retirement;
- `REQUIRED` — RAW cannot retire until a verified COLD archive exists.

The archive policy is deployment/dataset configuration, never inferred dynamically from disk pressure.

A period cannot silently switch from `REQUIRED` to `OPTIONAL/NONE` because the operational disk is full.

### 11.2 Architectural boundary

Cold archive is implemented as a dedicated export/catalog capability, logically separate from:

- normal telemetry ingestion;
- P4 normal historical queries;
- Modbus/Metasys;
- the Storage Guardian decision loop.

Target repository boundary:

`infra/telemetry-archive/`

Conceptual flow:

```text
eligible frozen RAW cohort
        |
        v
Telemetry Archive Exporter
        |
        +-> deterministic extract
        +-> Parquet/ZSTD files
        +-> manifest/checksums
        +-> external archive backend
        +-> read-back verification
        |
        v
Archive Catalog = COMMITTED
        |
        v
P6 may retire RAW when all other gates pass
```

P6 may request/check archive status, but the archive component owns creation and verification.

### 11.3 Preferred archive format

The preferred canonical archive format is:

`Apache Parquet + ZSTD compression`

Reasons for the contract choice:

- structured typed columns;
- good compression for repetitive telemetry;
- column pruning for later forensic/export work;
- broad ecosystem support;
- portable outside Site Mapper/PostgreSQL;
- suitable for immutable time-partitioned objects.

The implementation may package multiple Parquet files under one archive cohort manifest.

The archive contract must not depend on proprietary database backup format as its only representation.

### 11.4 Full-fidelity meaning and archive source classes

P7 distinguishes two archive payload classes.

**CANONICAL RAW archive** preserves the complete canonical Timescale evidence needed to reconstruct/export the retired Site Mapper historical dataset.

For `telemetry_samples`, archive at least all identity columns, observed/received timestamps, message ID, state, V/I/P/E fields, raw current/calibration factor/calibration version, and any columns added by that schema version.

For `telemetry_entity_samples`, archive at least target ID/type, source identity, binding ID, received timestamp and complete `sample` JSON semantic content.

**SOURCE CAPTURE archive** is required when the customer/deployment requires original transport-envelope evidence. Canonical Timescale rows are not sufficient. The archive source must include the durable industrial capture record that actually holds the original envelope semantics (currently Mongo `industrial_events.envelopeJson` for captured events, plus related signal-history evidence where the archive profile requires it).

`industrial_observations` is a normalized signal series and is **not** a substitute for the original MQTT/SNMP envelope.

The current Mongo SOURCE CAPTURE has an independent TTL/retention mechanism (`INDUSTRIAL_RETENTION_DAYS`, default 90 days in current runtime). If SOURCE CAPTURE policy is `REQUIRED`, export must complete before `expiresAt`; P6 Timescale Guardian cannot stop or satisfy that TTL by keeping/dropping a Timescale chunk.

For JSON/JSONB content, archive preserves the complete semantic object. Byte-identical wire payload preservation, if contractually required, must be declared separately in the archive profile.

Archive schema evolves versionedly; unknown/new source columns/keys cannot be silently discarded.

### 11.5 Archive unit / cohort

The logical archive unit is a **retention cohort**, aligned to a fully eligible RAW time range and dataset.

A cohort records:

- dataset;
- exact UTC `[from,to)` range;
- underlying Timescale chunk IDs/ranges;
- source schema version;
- migration/P5 watermark;
- P3 frozen-rollup references;
- archive policy;
- one or more archive objects.

Prefer aligning archive cohorts with physical retirement chunks so the evidence being verified maps exactly to what P6 will later retire.

A single archive object must never mix eligible and protected RAW ranges in a way that makes later verification ambiguous.

### 11.6 Archive backend abstraction

The archive writer targets a provider-neutral backend contract.

Supported target classes may include:

- dedicated external/local filesystem mounted on a different physical storage device;
- NAS/NFS or equivalent network filesystem;
- S3-compatible object storage;
- customer-managed object/archive storage through an adapter.

Site Mapper must not hard-code one cloud vendor into telemetry semantics.

The backend contract requires:

- create/write object;
- read object/range;
- stat/metadata;
- list by archive identity/prefix;
- immutable/finalized object semantics;
- delete only through explicit archive-retention administration, never P6 RAW cleanup.

### 11.7 Physical separation rule

For `REQUIRED` archive policy, the final verified archive MUST reside outside the pressured operational storage domain.

Preferred hierarchy:

1. independent object storage / remote archive;
2. NAS/external storage;
3. separate physical disk/filesystem with independently monitored capacity.

The same physical SSD/filesystem that contains `site_mapper_timescale_data` is **not** an acceptable final REQUIRED archive target.

A temporary staging file may exist locally only when P6 capacity checks prove sufficient working headroom.

Creating COLD forever on the same disk would convert:

`RAW pressure -> archive pressure`

and therefore does not solve the finite-storage problem.

### 11.8 Archive object naming / identity

Archive paths/keys are deterministic and collision-resistant.

Logical layout equivalent to:

```text
site-mapper/
  telemetry/
    archive-version=<version>/
      dataset=<dataset>/
        year=<YYYY>/
          month=<MM>/
            cohort=<archive_id>/
              part-00000.parquet
              part-00001.parquet
              manifest.json
```

Exact directory syntax is implementation-specific, but object identity must not depend on mutable human labels.

Stable archive identifiers and UTC ranges are mandatory.

### 11.9 Manifest contract

Every archive cohort has a manifest containing at least:

- archive ID;
- archive contract/version;
- source dataset;
- source schema/version;
- UTC from/to;
- source Timescale chunk identifiers/ranges;
- P5 migration run/watermark reference;
- P3 frozen-rollup references;
- row count;
- per-file row count;
- uncompressed logical byte estimate where available;
- physical compressed file size;
- compression codec;
- file/object path/key;
- per-file SHA-256 checksum;
- detached/catalog SHA-256 digest of the finalized manifest bytes (the manifest does not recursively contain its own digest);
- created timestamp;
- exporter version;
- archive backend/target identity;
- verification timestamp;
- verification method/results;
- archive lifecycle status;
- optional encryption metadata that does not expose secrets.

A manifest becomes immutable after the archive reaches `COMMITTED`. `VERIFIED` means object/content checks passed; `COMMITTED` additionally means the final manifest/catalog state is durable. Corrections create a new revision/archive ID.

### 11.10 Checksum authority

The canonical archive-integrity checksum is computed over the final stored object bytes, using SHA-256 or a stronger explicitly versioned digest.

Backend ETag alone is not sufficient as the cross-provider integrity contract because ETag semantics vary by backend/multipart implementation.

For each file:

```text
write final bytes
-> SHA-256
-> store
-> read back
-> SHA-256 again
-> compare
```

A mismatch means the archive is not VERIFIED.

### 11.11 Atomic publish lifecycle

Archive state progresses:

```text
PLANNED
-> EXPORTING
-> STAGED
-> VERIFYING
-> VERIFIED
-> COMMITTED
```

Failure states include:

- `FAILED_EXPORT`;
- `FAILED_CHECKSUM`;
- `FAILED_READBACK`;
- `FAILED_ROWCOUNT`;
- `FAILED_SCHEMA`;
- `FAILED_BACKEND`.

A partially written object is never considered an archive.

Preferred publication sequence:

1. create archive ID and immutable export plan;
2. stream source cohort in deterministic order;
3. write temporary/staging object(s);
4. close/finalize Parquet metadata;
5. calculate checksums/counts;
6. upload/move to final immutable location;
7. reopen final objects from the target backend;
8. verify schema/count/checksum/content probes;
9. publish final manifest;
10. mark object/content checks `VERIFIED`, durably commit the final manifest/catalog, then mark the archive `COMMITTED`.

Only `COMMITTED` can satisfy a P6 `ARCHIVE_REQUIRED` gate.

### 11.12 Deterministic extraction

Archive export is deterministic for one frozen source cohort.

Source rows are read with a stable ordering based on the strongest available canonical identity/time/event key.

The export process records:

- source transaction/snapshot boundary where required;
- exact `[from,to)`;
- row count;
- source chunk set;
- schema version.

The source cohort must already be P5/P3 FROZEN before REQUIRED archive finalization so normal ingestion cannot mutate the period being archived.

A repeated export of the same immutable cohort should produce semantically identical rows even if physical Parquet encoding/file boundaries differ.

### 11.13 Streaming and bounded memory

Archive creation must not load a whole historical chunk into application memory.

Exporter requirements:

- server-side/batched cursor or equivalent bounded extraction;
- bounded Parquet row groups;
- bounded memory;
- bounded concurrency;
- backpressure;
- live-ingestion priority;
- pause/resume capability.

Archive export is subordinate to operational telemetry, like P5 backfill and P6 maintenance.

### 11.14 Local staging capacity

Before local staging begins, calculate:

```text
required_staging_bytes
+ PostgreSQL/OS safety reserve
< available operational free bytes
```

If not provable:

- stream directly to remote backend where supported; or
- refuse the archive attempt with `BLOCKED_ARCHIVE_CAPACITY`.

P7 never consumes the last free operational space attempting to make a copy.

Temporary files are cleaned after success/failure using an auditable cleanup path, but cleanup never deletes a VERIFIED final object.

### 11.15 Archive verification levels

A REQUIRED archive must pass all mandatory verification levels:

**L1 — Object integrity**

- final objects exist;
- expected sizes are present;
- SHA-256 read-back matches.

**L2 — Structural integrity**

- Parquet footer/schema readable;
- expected columns/types/version present;
- all files can be opened.

**L3 — Dataset integrity**

- total row count matches frozen source cohort;
- identity/time boundaries match manifest;
- no object lies outside requested cohort;
- no duplicate/missing partition according to export plan.

**L4 — Content probes**

Deterministic sample/probe rows are read from the archive and compared with the source cohort, including:

- earliest row;
- latest row;
- selected deterministic identities/timestamps;
- JSON content where applicable;
- calibration/provenance fields.

**L5 — Restore/read-path proof**

Before enabling REQUIRED archive policy in production, UAT must prove that a verified archive can be read into an isolated restore/export workflow.

A production archive need not perform a full restore before every RAW drop; L1-L4 are per-cohort gates after the restore mechanism itself has been certified by L5.

### 11.16 Encryption and credentials

Archive credentials and encryption keys are not stored in manifests, logs or Git.

For remote/object storage:

- credentials come from deployment secret management/environment;
- least privilege is preferred;
- archive writer receives write/read/stat permissions needed for its prefix;
- normal UI does not receive archive credentials.

For archive data at rest:

- provider/filesystem encryption may satisfy the deployment requirement;
- optional application-level encryption may be added by a versioned archive profile when customer/security requirements demand it.

Encryption must not make checksum verification or recovery dependent on undocumented/manual secrets.

### 11.17 Immutability and retention

A COMMITTED archive is immutable from the perspective of normal Site Mapper runtime.

P6 cannot delete COLD objects.

COLD retention/deletion is a separate administrative policy with separate authorization/audit.

If object-lock/WORM capability is available and required by customer policy, the backend adapter may use it, but Site Mapper's correctness does not assume every backend provides WORM.

A replacement/re-export produces a new archive revision and supersession relation; it does not silently overwrite the old verified manifest/object.

### 11.18 Archive catalog

Site Mapper maintains a small permanent archive catalog outside COLD files themselves.

Catalog fields include at least:

- archive ID;
- dataset;
- range;
- policy;
- backend;
- object/manifest locator;
- checksum summary;
- lifecycle status;
- verification timestamp;
- row count/bytes;
- source chunk references;
- superseded-by relation;
- restore/rehydration status;
- last verification result.

P6 consults this catalog when determining whether `ARCHIVE_REQUIRED` is satisfied.

The catalog is permanent operational metadata and never a RAW-retention candidate.

### 11.19 Normal query isolation

P4 normal historical queries never depend on COLD.

Normal UI path remains:

```text
RAW / HOURLY / DAILY / MONTHLY
```

not:

```text
chart zoom
-> fetch old Parquet
-> rehydrate automatically
```

This keeps normal historical latency/predictability independent from archive backend availability.

If COLD is offline but P3 permanent rollups remain online:

- Current State works;
- Lifetime works;
- normal historical charts work;
- only archive-specific forensic/export operations are unavailable.

### 11.20 Archive retrieval modes

P7 defines two explicit archive retrieval operations.

**Export/read-only forensic mode**

- stream selected archived rows to an authorized administrative export;
- does not write them back into production Timescale;
- preferred when the goal is inspection/evidence delivery.

**Rehydration mode**

- restores selected archive data into an isolated/recovery storage namespace;
- never inserts blindly into active RAW hypertables;
- never advances P1 lifetime;
- never changes P2 Current State;
- never causes Modbus/UI LIVE publication;
- never makes old events appear newly ingested.

Rehydration is administrative and explicit.

### 11.21 Rehydration namespace

Restored archive data must be clearly distinguishable from active production RAW.

Preferred model:

```text
COLD archive
-> isolated rehydration/import namespace
-> validation
-> optional forensic P4-compatible query adapter
```

It is prohibited to replay archived rows through normal ingest endpoints to "restore history".

That would risk:

- duplicate energy;
- Current State rollback;
- alarms;
- Modbus side effects;
- event-id conflicts.

If a future feature exposes rehydrated data through P4, the router must explicitly label:

`sourceTier = COLD_REHYDRATED`

and keep it outside current/live semantics.

### 11.22 Restore exactness

A restore/export operation must preserve:

- original observed/received timestamps;
- original canonical identities;
- historical topology IDs;
- source identity;
- message/event IDs;
- calibration/provenance;
- raw JSON semantic content;
- archive/schema version.

Restore timestamp is separate metadata and never replaces original observation timestamps.

### 11.23 COLD availability is not semantic authority

COLD is evidence storage, not the primary source for:

- lifetime;
- current state;
- permanent rollups;
- topology;
- Modbus.

If an archive conflicts with P3/P5-certified permanent state, Site Mapper does not silently choose the archive.

The conflict becomes an explicit reconciliation/audit case.

### 11.24 Multiple archive copies

The core contract requires one VERIFIED copy when policy is `REQUIRED`.

Deployments may require additional replication, such as:

- primary object storage;
- secondary offline/customer copy.

Replication count is a deployment durability/SLA decision, not electrical semantics.

P6 only treats `ARCHIVE_REQUIRED` as satisfied when the configured required-copy policy is met.

### 11.25 Archive health verification

Verified archives may be periodically rechecked without touching RAW.

Periodic audit can perform:

- object existence/stat;
- checksum readback on full or scheduled subsets;
- manifest/catalog consistency;
- backend accessibility;
- restore drill according to operational policy.

A later archive-integrity failure does not retroactively alter P3 history or P1/P2 state, but it raises an archive durability alarm and may suspend further RAW retirement under REQUIRED policy until archive health is restored.

### 11.26 Failure behavior

Archive failures fail closed for REQUIRED policy.

Examples:

**backend unavailable**

`archive FAILED/BLOCKED -> RAW retained`

**checksum mismatch**

`FAILED_CHECKSUM -> RAW retained`

**row-count mismatch**

`FAILED_ROWCOUNT -> RAW retained`

**local staging insufficient**

`BLOCKED_ARCHIVE_CAPACITY -> RAW retained`

**archive succeeds but catalog commit fails**

archive object may exist, but P6 still treats policy as unsatisfied until the archive/catalog is reconciled to VERIFIED/COMMITTED.

No "file probably exists" heuristic authorizes deletion.

### 11.27 Archive deletion policy

Deleting COLD is outside Storage Guardian's RAW-reclamation loop.

If archive retention is ever finite, it requires its own contract including:

- archive minimum retention;
- authorization;
- legal/customer hold;
- replicated-copy requirements;
- audit;
- deletion verification.

Until such a contract exists, VERIFIED COLD is treated as administratively retained.

### 11.28 Capacity accounting

P10 capacity planning must treat archive storage separately from operational RAW storage.

For each deployment calculate:

- expected RAW export rate;
- archive compression ratio measured from representative telemetry;
- annual COLD growth;
- archive retention horizon;
- replication factor;
- backend overhead/cost;
- staging requirement.

If COLD is indefinite, archive capacity is also indefinite/growing and must have its own lifecycle/cost plan.

Moving RAW to COLD does not make storage growth mathematically disappear.

### 11.29 Existing-repo impact

There is currently no archive/Parquet/object-storage implementation in `main`.

The current telemetry-store dependency set contains only `psycopg[binary]`.

Therefore BUILD will require an explicit new archive dependency/runtime boundary rather than silently adding heavy archive libraries to the hot telemetry-store process.

Preferred deployment shape is a separate archive/maintenance image or process sharing database access but not ingest request handling.

This keeps Parquet/object-storage dependencies and archive CPU/IO isolated from LIVE telemetry.

### 11.30 P7 acceptance scenarios

P7 is implementation-ready only if these scenarios have deterministic expected outcomes:

1. **Policy NONE:** eligible RAW can retire without COLD after all non-archive gates pass.
2. **Policy OPTIONAL + backend unavailable:** archive fails; retirement may continue only if policy truly remains OPTIONAL and all semantic gates pass.
3. **Policy REQUIRED + backend unavailable:** RAW remains.
4. **Required archive on same physical operational disk:** not accepted as final verified target.
5. **Remote/direct streaming:** archive completes without unsafe local staging.
6. **Multi-file cohort:** manifest row counts equal sum of files and source cohort.
7. **SHA mismatch:** archive fails verification and RAW remains.
8. **Unreadable Parquet footer/schema:** archive fails.
9. **JSON telemetry_entity_samples:** complete semantic JSON survives export/readback.
10. **Calibration/provenance fields:** survive archive/restore.
11. **Archive exporter restart:** resumes/restarts idempotently without publishing two committed archives for the same plan unnoticed.
12. **Source cohort frozen:** repeated export yields semantically identical evidence.
13. **Catalog commit failure after object upload:** P6 still blocks deletion until reconciled.
14. **RAW dropped after COMMITTED archive:** normal P4 history remains on P3 rollups; COLD is not queried.
15. **Archive backend later offline:** Current/Lifetime/normal history remain operational.
16. **Forensic export:** archived data can be read without production rehydration.
17. **Rehydration:** old rows do not advance P1, alter P2, emit Modbus, or appear as live telemetry.
18. **Restore timestamps:** original timestamps preserved.
19. **Archive conflict with certified rollup:** explicit reconciliation required; no silent authority switch.
20. **Periodic integrity failure:** alarm raised and further REQUIRED-policy retirement can be suspended.
21. **COLD deletion request:** cannot be performed by P6 RAW Guardian.
22. **Staging disk low:** archive refuses rather than exhausting operational storage.

### 11.31 P7 frozen invariants

1. COLD is optional by core architecture; per-dataset policy explicitly chooses NONE/OPTIONAL/REQUIRED.
2. REQUIRED COLD must be VERIFIED before corresponding RAW can retire.
3. Parquet + ZSTD is the preferred portable canonical archive format.
4. Required final archive must be outside the pressured operational storage domain.
5. Same-disk COLD is not a valid permanent solution to RAW pressure.
6. Every archive cohort has immutable manifest, schema/version, counts and SHA-256 checksums.
7. Verification includes actual readback from the final archive target.
8. Backend ETag alone is not the canonical integrity proof.
9. Archive export is deterministic, bounded and subordinate to live ingestion.
10. P6 never treats a partial/staged/unverified file as an archive.
11. Normal P4 historical queries never depend on COLD availability.
12. COLD rehydration is explicit, isolated and cannot mutate Current/Lifetime/LIVE/Modbus.
13. Archived rows preserve original timestamps, identity and provenance.
14. Archive catalog is permanent operational metadata.
15. COLD deletion/retention is a separate administrative contract, never the P6 RAW cleanup loop.
16. Archive capacity/cost must be planned separately; COLD does not eliminate long-term storage growth.

## 12. P8 — Timescale Lifecycle Safety

**P8 status:** planned/frozen for implementation design. No continuous aggregate, refresh policy, retention policy, chunk drop or schema change is authorized by this section alone.

P8 defines how Site Mapper uses TimescaleDB without allowing background refresh, retention or chunk lifecycle behavior to invalidate P1-P7 guarantees after RAW has been retired.

### 12.1 Existing Timescale baseline

Current `main` uses Timescale hypertables for:

- `telemetry_samples` on `observed_at`;
- `telemetry_entity_samples` on `received_at`;
- `industrial_observations` on `observed_at`.

No automatic RAW retention policy exists today for these telemetry datasets.

No P3 HOURLY/DAILY/MONTHLY continuous aggregate lifecycle exists yet.

Therefore BUILD must add lifecycle semantics explicitly; it must not assume Timescale's defaults already match the Site Mapper contract.

### 12.2 Timescale hazard being controlled

Timescale continuous aggregates can preserve summarized historical data after RAW is removed **only if their refresh windows no longer overlap the deleted RAW period**.

If a continuous aggregate is refreshed over a range whose underlying RAW was deleted, the aggregate can be recomputed to reflect that deletion and the previously retained summary can disappear.

Therefore Site Mapper must never treat a materialized aggregate row as permanently safe merely because it existed before `drop_chunks`.

The refresh boundary itself is part of the data-retention safety contract.

### 12.3 Canonical lifecycle states

Historical rollup/range lifecycle is:

```text
OPEN
  -> FINALIZED
  -> VERIFIED
  -> FROZEN
  -> ARCHIVE_COMMITTED(if policy requires)
  -> RAW_RETIREMENT_READY
  -> RAW_DROPPED
```

These are Site Mapper lifecycle states, not inferred only from Timescale job state.

**OPEN**

- current/recent bucket;
- normal ingest and permitted late evidence may still change it;
- automatic refresh is allowed.

**FINALIZED**

- lateness window closed;
- no normal ingestion should mutate the historical bucket;
- rollup refresh/recompute may still occur for controlled verification.

**VERIFIED**

- P3/P5 reconciliation passed;
- statistics/energy/topology/provenance checks passed;
- downstream DAILY/MONTHLY state is consistent.

**FROZEN**

- canonical permanent content/revision is sealed;
- automatic refresh may no longer target this range;
- any future correction requires explicit reconciliation/versioned revision.

**ARCHIVE_COMMITTED(if policy requires)**

- P7 object/content verification passed and the final manifest/catalog is durably `COMMITTED`; OPTIONAL/NONE policies may skip this state according to policy.

**RAW_RETIREMENT_READY**

- all P6 semantic, archive and chunk-safety gates pass.

**RAW_DROPPED**

- source RAW chunk no longer exists online;
- P3 permanent rollups remain authoritative.

### 12.4 Lifecycle is range-aware

Lifecycle is tracked by exact UTC range and canonical dataset/provenance family.

It is not enough to store:

`hour = FROZEN`

without knowing which dataset/identity/provenance revision it refers to.

Logical lifecycle key includes at least:

- source dataset;
- rollup dataset/resolution;
- UTC `[from,to)`;
- canonical/provenance family;
- revision/schema version.

This allows one physical time range to be FROZEN for one dataset while remaining OPEN/PARTIAL for another.

### 12.5 RAW chunk eligibility vs rollup bucket eligibility

Timescale drops RAW by complete chunk, while P3 lifecycle is defined by logical buckets/ranges.

Therefore a RAW chunk is retirement-ready only if **every logical period and every required provenance family contained in the chunk** is already safe.

Conceptually:

```text
RAW chunk: 00:00 ---------------- 06:00

00-01 FROZEN
01-02 FROZEN
02-03 FROZEN
03-04 FROZEN
04-05 OPEN
05-06 OPEN

=> whole RAW chunk PROTECTED
```

No row-level deletion is used to bypass this mismatch.

### 12.6 Continuous aggregates are implementation mechanism, not authority

P3 permanent rollup semantics are the contract.

Timescale continuous aggregates may be used to implement some rollups if they can satisfy:

- mergeable statistical state;
- historical topology/provenance segmentation;
- energy boundary splitting;
- lifecycle freeze;
- revision/audit requirements;
- safe refresh exclusion after RAW deletion.

If native continuous aggregates cannot safely model one required contract, ordinary permanent PostgreSQL/Timescale rollup tables populated by controlled jobs are acceptable and preferred over weakening the semantics.

P8 does **not** mandate continuous aggregates for every P3 tier.

### 12.7 Preferred split: mutable recent vs immutable old

Implementation should maintain two conceptual regions:

```text
RECENT / MUTABLE
  OPEN + FINALIZED
  eligible for automatic refresh

OLD / IMMUTABLE
  VERIFIED + FROZEN + RAW_DROPPED
  excluded from automatic refresh
```

The refresh frontier moves forward over time.

It never moves backward automatically across FROZEN history.

### 12.8 Automatic refresh window rule

For every continuous-aggregate/automatic refresh mechanism:

`automatic refresh target range MUST be disjoint from every FROZEN or RAW_DROPPED range`

The guard is range-based, not merely "later than the oldest retired timestamp".

If the implementation uses a simple rolling `start_offset`, its oldest refreshable instant must be at or after the **newest end boundary** of the protected retired/frozen prefix for that aggregate.

If RAW retirement contains holes because an old chunk is held/protected while a newer chunk is retired, a single rolling refresh window may cross a dropped hole. In that situation Site Mapper must either prohibit the leapfrog and keep a contiguous retirement frontier, or use a rollup/refresh implementation capable of exact-range exclusion and prove it in P11.

No open-ended `start_offset = NULL` is allowed on a production continuous aggregate whose historical RAW is intentionally retired while its aggregate must survive.

### 12.9 No open-ended destructive refresh

The following is prohibited on permanent production rollups after retention activation:

- open-ended automatic refresh to the beginning of time;
- open-ended manual refresh over RAW-DROPPED history;
- "refresh everything" maintenance scripts;
- rebuild jobs that do not first check lifecycle/RAW availability.

A manual refresh request must specify a bounded range.

The system validates that the complete requested range is refresh-eligible before executing it.

### 12.10 Refresh eligibility

A rollup range may be refreshed automatically/manually only when:

- lifecycle is OPEN or explicitly FINALIZED-but-not-FROZEN;
- source RAW still exists for the full required range;
- no P7/P6 retirement operation currently owns the range;
- required neighboring interval context exists for energy boundary calculations;
- no reconciliation lock blocks mutation.

FROZEN or RAW_DROPPED ranges fail refresh eligibility.

### 12.11 Freeze barrier

The transition:

`VERIFIED -> FROZEN`

creates a durable **freeze barrier**.

The barrier records:

- range;
- rollup revision;
- verification checksum/digest where practical;
- source RAW watermark;
- schema version;
- calibration/authority/topology provenance versions;
- downstream DAILY/MONTHLY reconciliation status;
- frozen_at.

After the barrier:

- automatic refresh excludes the range;
- normal ingest cannot mutate it;
- P6 may use it as permanent evidence;
- revision requires explicit unfreeze/reconciliation workflow.

### 12.12 Freeze ordering relative to archive/drop

Required order:

```text
FINALIZE
-> VERIFY
-> FREEZE
-> ARCHIVE if REQUIRED
-> mark RAW_RETIREMENT_READY
-> DROP RAW
```

Archive must read a stable FROZEN cohort.

RAW cannot be dropped before FROZEN.

FROZEN does not imply RAW is already deleted.

### 12.13 Energy neighbor dependency

P3 energy intervals may cross hour boundaries.

Therefore freezing/dropping one bucket must account for the boundary interval linking it with the next bucket.

The rollup builder must materialize/split that interval deterministically before either neighboring RAW range becomes unavailable.

A bucket is not fully VERIFIED merely because all observations strictly inside its `[from,to)` range were processed; required adjacent anchor evidence for boundary energy must also have been resolved.

Once energy delta pieces are materialized into both buckets, old RAW anchors are no longer required for that boundary.

### 12.14 Current incomplete bucket

The newest incomplete bucket remains OPEN.

Automatic materialization should normally exclude the current incomplete bucket from permanent materialization/finalization because it is still receiving writes.

P4 may serve recent RAW directly or merge an OPEN rollup for current charts.

Site Mapper must not mark an incomplete UTC hour/day/month FROZEN merely because a scheduler ran.

### 12.15 Late-arrival window

Each source/profile has a configured lateness allowance.

A bucket remains OPEN until:

`bucket_end + allowed_lateness`

has passed and required source/provenance evidence has settled.

After that it may move to FINALIZED.

Exact lateness is source-specific/deployment-specific.

No universal "5 minutes late is always safe" constant is frozen here.

### 12.16 FINALIZED is not FROZEN

FINALIZED means normal lateness is closed.

It may still need:

- P5 reconciliation;
- QDF certified cross-feed validation;
- DAILY/MONTHLY composition;
- archive preparation;
- integrity verification.

Only FROZEN is the permanent no-normal-refresh boundary.

This separation is intentional.

### 12.17 DAILY and MONTHLY dependencies

A DAILY bucket may be finalized/frozen only after all required HOURLY contributors are VERIFIED/FROZEN or explicitly represented by known-gap/no-data evidence.

A MONTHLY bucket may be finalized/frozen only after all required DAILY contributors are VERIFIED/FROZEN.

A parent rollup cannot become more authoritative than unresolved children.

If a child is later revised through explicit reconciliation, dependent parent revisions must be rebuilt/versioned before they can be FROZEN again.

### 12.18 Rollup revision model

FROZEN history is immutable by normal jobs but correctable through explicit revision.

Revision flow:

```text
FROZEN revision N
-> RECONCILIATION_REQUESTED
-> controlled source/evidence review
-> build revision N+1
-> verify descendants/parents
-> freeze revision N+1
-> mark N superseded
```

Revision N remains auditable.

No in-place silent overwrite of certified historical truth.

If RAW was already dropped, a revision may use:

- P7 COLD evidence;
- retained permanent lower-tier data;
- explicit operator evidence;

but the source limitations must be recorded.

### 12.19 Continuous-aggregate policy change safety

Any deployment/change that modifies:

- refresh `start_offset`;
- refresh `end_offset`;
- schedule interval;
- RAW retention horizon;
- chunk interval;
- compression policy;
- continuous aggregate definition;

must run a lifecycle compatibility check first.

The check proves that the new refresh window cannot overlap RAW-DROPPED ranges whose permanent aggregate must survive.

A configuration change that would violate the freeze barrier is rejected.

### 12.20 Retention policy stance

P6 Storage Guardian remains the authoritative destructive controller.

P8 therefore prefers **no independent Timescale automatic RAW retention policy** for Guardian-managed datasets.

Reason:

an autonomous age-based `add_retention_policy` could drop a chunk without checking:

- P1;
- P2;
- P3;
- P4;
- P5;
- P7;
- manual holds;
- filesystem pressure.

If Timescale native retention is ever used, it must be only as an implementation mechanism behind equivalent Guardian-approved eligibility gates, not as an independent scheduler.

Default Site Mapper contract:

`Guardian owns RAW drop authorization.`

### 12.21 Compression policy

Timescale compression may be used for RAW or rollups, but compression is not retention.

Compressed RAW remains RAW and remains subject to P6/P8 eligibility.

Compression/decompression operations must not:

- modify P1/P2 state;
- alter rollup semantics;
- reopen FROZEN history;
- consume unsafe temporary space under storage pressure.

P10 capacity modeling uses measured compressed sizes when compression is enabled.

### 12.22 Schema migrations

Schema changes affecting RAW/rollups require explicit lifecycle handling.

Rules:

- schema migration must not silently invalidate FROZEN rollup semantics;
- old frozen rows retain their schema/version;
- new schema version is additive/versioned where semantics change;
- migration code knows how P4 reads multiple historical schema versions;
- destructive "rewrite all history" is not the default migration strategy.

If physical column addition is backward-compatible, older frozen rows may naturally carry null/not-applicable values.

Semantic changes require a new rollup schema/contract version.

### 12.23 Hypertable/chunk metadata inventory

Guardian/P8 need runtime access to authoritative Timescale metadata such as:

- hypertables;
- chunks;
- chunk time ranges;
- compressed/uncompressed state;
- approximate sizes;
- continuous aggregate definitions;
- refresh policies/jobs;
- job status/failures.

Exact catalog views/APIs are implementation details and must be validated against the deployed Timescale version.

Site Mapper does not hard-code internal Timescale catalog table names when supported information views/APIs exist.

### 12.24 Job health

Timescale background job health is part of historical readiness.

Monitor at least:

- refresh job last success;
- consecutive failures;
- next run;
- runtime duration;
- refresh lag;
- affected aggregate;
- compression job health when used.

A range cannot be promoted to VERIFIED/FROZEN based on a rollup whose refresh job is failing or behind the required watermark.

### 12.25 Failed refresh behavior

If automatic rollup refresh fails:

- keep source RAW;
- do not advance lifecycle watermark;
- mark range not retirement-ready;
- alarm when lag exceeds operational tolerance.

Storage Guardian sees the missing FROZEN watermark and therefore cannot retire the source chunk.

This makes rollup failure safe by default.

### 12.26 Drop transaction ordering

Before `drop_chunks` or equivalent exact chunk retirement:

1. acquire Guardian destructive leadership;
2. acquire/verify range lifecycle lock;
3. verify chunk identity/range still matches the approved intent;
4. verify all rollup freeze barriers;
5. verify refresh policies no longer cover the chunk range;
6. verify REQUIRED archive state;
7. write P6 retirement INTENT;
8. execute chunk drop;
9. verify chunk absence;
10. verify frozen rollups remain present/queryable;
11. write retirement RESULT.

The system must not modify refresh boundaries **after** dropping the chunk as a repair step.

Refresh exclusion is a prerequisite.

### 12.27 Post-drop anti-refresh guarantee

After RAW_DROPPED, the system continuously guarantees:

- no automatic refresh policy overlaps the dropped range;
- no normal manual refresh accepts the dropped range;
- no backfill job treats the dropped range as mutable;
- P4 reads the frozen permanent tier;
- P6 audit and freeze metadata remain available.

A periodic lifecycle auditor may compare:

`RAW_DROPPED ranges vs active refresh windows`

and alarm/pause Guardian if overlap is detected.

### 12.28 Policy drift detection

Operational drift can happen after upgrades/manual DBA changes.

P8 requires a policy auditor that detects at least:

- new/changed retention policies;
- new/changed refresh policies;
- unexpected continuous aggregate definition changes;
- unexpected chunk-interval changes;
- disabled/failing jobs;
- refresh windows overlapping FROZEN/RAW_DROPPED history;
- unknown hypertables entering destructive policy scope.

Policy drift does not automatically "fix" production destructively.

It:

- marks lifecycle safety DEGRADED;
- pauses P6 ACTIVE retirement;
- raises operator alarm;
- requires reviewed reconciliation/config correction.

### 12.29 Database restore / disaster recovery interaction

After PostgreSQL/Timescale restore from backup:

- do not assume lifecycle watermarks still match physical chunks/aggregates;
- run lifecycle reconciliation;
- compare P5/P6/P7 catalogs with actual Timescale state;
- re-establish refresh frontier;
- verify P1/P2 state;
- leave P6 in OBSERVE until consistency passes.

A database restore may resurrect RAW chunks previously dropped or restore an older policy configuration.

Guardian cannot become ACTIVE until physical and logical lifecycle state agree again.

### 12.30 Version pinning and upgrade gate

The current compose uses:

`timescale/timescaledb:latest-pg16`

For production retention lifecycle this is too weak as a reproducibility contract.

Before BUILD/production activation, P8 requires:

- pin an approved Timescale image/version;
- record PostgreSQL + Timescale extension version;
- validate lifecycle/continuous aggregate behavior against that exact version;
- run retention/refresh UAT before upgrade;
- upgrade intentionally, not by automatically pulling a new `latest` image.

An upgrade may change operational behavior even when SQL remains syntactically compatible.

### 12.31 Real-time aggregate behavior

If Timescale real-time continuous aggregate behavior is used, it is only a query optimization for recent mutable periods.

It does not change the freeze/retention contract.

P4 still declares actual effective resolution and source tier.

FROZEN old history never depends on querying deleted RAW through a real-time aggregate feature.

### 12.32 Chunk interval planning

Because P6 cannot drop a partially protected chunk, chunk interval affects reclaim responsiveness.

P10 should choose/validate chunk intervals so:

- chunks are not so large that a small protected tail blocks excessive old RAW;
- chunks are not so tiny that metadata/management overhead becomes unreasonable;
- interval aligns reasonably with expected RAW retention and ingestion volume.

P8 does not freeze a universal chunk interval.

Existing chunks are discovered and respected as they are.

### 12.33 Industrial observations

`industrial_observations` remains outside destructive lifecycle because its current schema explicitly states no automatic deletion policy.

P8 may inventory its chunks/jobs for capacity awareness.

It may not:

- add retention;
- freeze/drop its RAW;
- create a replacement lifecycle;

until a separate contract defines its permanent historical representation and consumer dependencies.

### 12.34 Lifecycle audit ledger

Every lifecycle transition records at least:

- dataset/range/provenance;
- previous state;
- new state;
- rollup revision;
- source RAW watermark;
- verification reference;
- refresh-policy version;
- archive reference if any;
- actor/job;
- timestamp;
- reason;
- error/exception.

This ledger is permanent.

No transition to FROZEN or RAW_DROPPED exists only as an implicit inference from "rows happen to be present/absent".

### 12.35 Lifecycle safety diagnostics

Operations must expose:

- current refresh frontier;
- oldest OPEN range;
- oldest FINALIZED-not-verified range;
- oldest VERIFIED-not-frozen range;
- newest FROZEN range;
- RAW-retired frontier;
- active refresh policy windows;
- refresh lag;
- failed Timescale jobs;
- policy drift status;
- chunk count/size by protected/eligible state;
- lifecycle safety state: `HEALTHY | DEGRADED | BLOCKED`.

### 12.36 P8 acceptance scenarios

P8 is implementation-ready only if these scenarios have deterministic expected outcomes:

1. **OPEN hour:** automatic refresh may update it; RAW protected.
2. **FINALIZED hour:** controlled refresh allowed; RAW still protected.
3. **VERIFIED hour:** cannot retire RAW until freeze barrier is committed.
4. **FROZEN hour:** normal automatic/manual refresh cannot target it.
5. **RAW dropped:** subsequent scheduler run does not remove frozen aggregate history.
6. **Open-ended refresh configured accidentally:** policy auditor flags DEGRADED and P6 pauses.
7. **Manual refresh over dropped range:** rejected by Site Mapper lifecycle guard.
8. **Chunk spans OPEN + FROZEN:** chunk remains protected.
9. **Daily dependency incomplete:** daily cannot freeze.
10. **Monthly dependency incomplete:** monthly cannot freeze.
11. **Energy interval crosses boundary:** both bucket pieces are materialized before older RAW retirement.
12. **Late data before freeze:** permitted according to lateness profile and recomputed.
13. **Late data after freeze:** explicit reconciliation/revision required.
14. **Refresh job failure:** watermark stops; RAW remains.
15. **Policy change expands refresh into dropped history:** rejected/flagged before activation.
16. **Guardian drop:** refresh exclusion verified before destructive SQL.
17. **Post-drop probe:** frozen rollup remains queryable.
18. **Compression:** does not make RAW retirement-ready automatically.
19. **Schema version change:** frozen old semantics remain readable/versioned.
20. **DB restore:** P6 returns to OBSERVE until lifecycle reconciliation passes.
21. **Timescale upgrade:** production image is pinned and lifecycle UAT passes before rollout.
22. **Unknown hypertable/industrial observations:** no destructive retention is applied.
23. **Policy drift:** P6 ACTIVE is paused rather than auto-deleting/fixing.
24. **Revision after freeze:** old revision remains auditable and new revision follows explicit reconciliation.
25. **Repeated scheduler runs:** FROZEN/RAW_DROPPED periods remain stable.

### 12.37 P8 frozen invariants

1. Site Mapper lifecycle state is explicit and authoritative; Timescale job state alone is insufficient.
2. Permanent rollup semantics are the contract; continuous aggregates are optional implementation machinery.
3. FROZEN ranges are excluded from all normal automatic refresh.
4. RAW_DROPPED ranges are never refreshed from missing RAW.
5. Open-ended refresh policies are prohibited where historical aggregates must survive RAW deletion.
6. Refresh exclusion is established before RAW drop, never after.
7. Guardian is the only normal authority for destructive RAW retirement.
8. No independent age-only Timescale retention policy may bypass P1-P7 gates.
9. Failed/lagging rollups block retirement safely.
10. Chunk retirement is complete-chunk only.
11. Boundary energy context is resolved before dependent RAW disappears.
12. FINALIZED and FROZEN are distinct lifecycle states.
13. DAILY/MONTHLY cannot outrun unresolved lower tiers.
14. Frozen history changes only through explicit versioned reconciliation.
15. Policy drift or lifecycle uncertainty pauses destructive retention.
16. Database restore/upgrade requires lifecycle reconciliation before ACTIVE retention resumes.
17. Production Timescale version must be pinned and certified; `latest-pg16` is not an acceptable final production lifecycle contract.
18. `industrial_observations` remains protected until its own retention/replacement contract exists.

## 13. P9 — Modbus / Metasys Compatibility

**P9 status:** planned/frozen for implementation design. No Modbus address, datatype, Unit ID, function-code, registry, missing-data policy or customer workbook change is authorized by this section alone.

P9 guarantees that P1-P8 may change internal persistence, lifetime ownership, current-state recovery, rollups and RAW retention **without changing the commissioned Site Mapper -> Metasys wire surface**.

### 13.1 Existing executable/customer baseline

The existing repository contract defines:

- Modbus TCP / MBAP;
- read-only FC04 — Read Input Registers;
- production/customer port 502 after approved OT publication;
- internal/default bridge listener 1502;
- source-to-Unit-ID mapping is explicit and must never be guessed from topology;
- customer mapping:
  - Unit ID 1 = QDF-2;
  - Unit ID 2 = QDF-4;
  - Unit ID 3 = QDF-5;
- 96 breakers per Unit ID;
- breaker labels 01-A..48-A then 01-B..48-B;
- four breaker measurements:
  - Voltage V;
  - Current A;
  - Power kW;
  - Energy kWh;
- IEEE-754 FLOAT32;
- two 16-bit registers per value;
- network big-endian bytes;
- high word first;
- zero-based Modbus PDU addressing;
- documentary 4xxxx references may be one-based for Metasys/operator handoff.

P9 freezes those characteristics.

### 13.2 Base breaker map is immutable

Per Unit ID:

```text
96 breakers
x 4 metrics
x 2 registers
= 768 registers
```

Base breaker block:

`0..767`

For internal circuit ordinal `n = 1..96`:

```text
base = (n - 1) * 8

Voltage = base + 0
Current = base + 2
Power   = base + 4
Energy  = base + 6
```

No hardening migration may shift these addresses.

The canonical runtime register-map module remains the executable allocation authority for the base map.

### 13.3 Base QDF total 00 is immutable

The existing client total block remains:

| Metric | Start offset | Unit |
| --- | ---: | --- |
| Voltage | 768 | V |
| Current | 770 | A |
| Power | 772 | kW |
| Energy | 774 | kWh |

Total block:

`768..775`

Offsets `776..1023` remain reserved under the current contract.

P1-P8 cannot repurpose those addresses.

### 13.4 Governed extension remains additive

The Metasys Eltek v1.3 governed extension begins at offset:

`1024`

The current runtime manifest is:

`config/industrial/modbus-points.metasys-eltek-v1.3.json`

Existing published extension points are immutable.

The registry implementation already enforces:

- published point removal/change is rejected;
- registry version cannot regress;
- adding points requires a new registry version.

P9 adopts that behavior as a hardening invariant.

### 13.5 Extension point layout and quality

The governed extension reserves three registers per point:

```text
address + 0 / +1 = value representation
address + 2      = bridge quality register
```

Current quality codes are:

| Code | Meaning |
| ---: | --- |
| 0 | UNOBSERVED |
| 1 | VALID |
| 2 | STALE |
| 3 | INVALID |
| 4 | UNKNOWN |
| 5 | OFFLINE |

The hardening does not reinterpret these codes.

Base breaker registers do not gain new adjacent quality registers; adding them would mutate the frozen base map.

### 13.6 Customer workbook authority — v1.3 CLOSED

The approved customer workbook `Modbus_TCP_v1.3.xlsx` is the authoritative external Modbus/Metasys contract for this release.

Direct inspection of the workbook freezes:

- Protocol: Modbus TCP;
- production TCP port: 502;
- Access: Read Only;
- Function Code: 04 — Read Input Registers;
- Addressing: 0-based / 4xxxx reference;
- Data Type: IEEE-754 FLOAT32;
- Registers per Point: 2;
- Word Order: ABCD / High Word First;
- Unit IDs: QDF-2 = 1, QDF-4 = 2, QDF-5 = 3;
- circuit 00 = Entire QDF Total;
- breakers 01-A..48-A = Feed A and 01-B..48-B = Feed B;
- engineering units V / A / kW / kWh;
- 388 base values per QDF and 1,164 base values total.

The workbook's Eltek Schedule also freezes the v1.3 extension addresses for every Unit ID:

- 1024 Input A Rated Current;
- 1027 Input A Voltage;
- 1030 Input A Current;
- 1033 Input A Power;
- 1039 Input B Rated Current;
- 1042 Input B Voltage;
- 1045 Input B Current;
- 1048 Input B Power;
- 1054 Total Current;
- 1057 Bus A Voltage;
- 1060 Bus B Voltage;
- 1063 Total Voltage;
- 1066 Total Power;
- 1069 Total Energy;
- 1072 Communication Status;
- 1075 Controller Alarm State;
- 1078 Alarm Severity.

Because the workbook declares the interface and extension as FLOAT32/two-register/high-word-first, the three status values at 1072/1075/1078 are **FLOAT32, no-units**, not UINT16.

The workbook status value semantics are:

- Communication Status: 0 OFFLINE / 1 LIVE / 2 STALE / 3 ERROR;
- Controller Alarm State: 0 RESOLVED/CLEAR / 1 ACTIVE;
- Alarm Severity: 0 NONE / 1 INFO / 2 WARNING / 3 CRITICAL.

The current runtime manifest already declares these extension points as FLOAT32 at the workbook addresses. The contradictory UINT16 sentence in the repository documentation is a documentation defect and is corrected on this planning branch.

Hardening rule: **the workbook is obeyed; telemetry/storage hardening may not reinterpret or mutate this wire contract.**

### 13.7 Engineering units remain frozen

Canonical internal units may differ from wire representation.

Current boundary:

```text
Voltage internal V   -> Modbus V
Current internal A   -> Modbus A
Power internal W     -> divide by 1000 -> Modbus kW
Energy internal kWh  -> Modbus kWh
```

No UI auto-scaling rule may change Modbus units.

Therefore:

- no automatic kWh -> MWh;
- no automatic kW -> MW;
- no scale-factor mutation;
- no hidden register reinterpretation.

If future customer requirements need additional scaled points, they require additive/versioned addresses.

### 13.8 P1 energy to breaker Energy registers

After hardening, breaker Energy publication is sourced from the P1 canonical logical lifetime for that breaker/circuit.

Conceptually:

```text
P1 energy_lifetime_kwh
-> P2 Current State
-> Modbus publication projection
-> existing breaker Energy FLOAT32 registers
```

Modbus never performs its own integration.

The sidecar does not infer energy from historical RAW.

The hardening therefore removes restart/retention dependency without changing the customer meaning of "current accumulated Site Mapper Energy".

### 13.9 Base QDF Total Energy

The current base sidecar recomputes Total Energy by summing all 96 breaker Energy slots only when all 96 are present and fresh enough under the sidecar's current freshness contract.

P9 preserves that contract:

```text
QDF total Energy
= SUM(unique 96 canonical breaker lifetime Energy values)
```

when the complete required breaker set is available under the existing publication/freshness rules.

P1/P2 make those breaker lifetime values durable; they do not create a second totalizer inside Modbus.

The QDF total Energy register remains at offset 774.

This circuit-00 value is an explicit **wire-compatibility current-scope sum** for the commissioned 96 QDF breaker positions. It is not the generic topology-parent lifetime definition from P0 and must not be reused to attribute historical energy across membership moves.

### 13.10 SNMP / Eltek extension Total Energy

The current v1.3 extension publishes `TOTAL_ENERGY` at offset 1069 per Unit ID.

Its semantic source is Site Mapper's durable SNMP-derived energy, not a raw SNMP energy passthrough.

P1 hardening may replace/normalize the internal durable accumulator implementation, but the wire semantic remains:

```text
accepted SNMP V/I
-> Site Mapper power/energy authority
-> durable canonical feed/QDF energy
-> TOTAL_ENERGY
-> kWh FLOAT32 wire representation
```

No source device raw EP field is promoted implicitly by P9.

### 13.11 Extension totals cannot overwrite base totals

The existing v1.3 manifest sets:

`legacyTotalMirror = false`

for governed TOTAL_* extension points.

P9 preserves this isolation.

Therefore:

```text
base total block 768..775
!=
extension TOTAL_* 1054+
```

The extension cannot silently overwrite client circuit 00 values.

### 13.12 Current State replaces historical reconstruction

P2 changes the internal source of current operational truth.

Target:

```text
P2 Durable Current State
        |
        v
Site Mapper projection
        |
        v
Modbus sidecar ephemeral latest image
        |
        v
Metasys FC04
```

The Modbus sidecar remains isolated from direct Timescale/Mongo queries.

P6 RAW deletion therefore must have zero effect on a Modbus read.

The extension projection paths that currently use `queryLatestEntities()` must migrate to the P2 Durable Current State backing source established by P2; their public/wire output does not change.

### 13.13 Sidecar restart / rehydration gap

The current base bridge endpoint `/internal/accepted-breaker` is a LIVE-ingest path.

Current `ModbusLatestState.apply()` rejects a breaker sample whose `receivedAt` differs from current bridge time by more than 60 seconds.

Therefore P2 restart hydration cannot safely be implemented by replaying an old durable Current State sample through the existing LIVE endpoint with a falsified current timestamp.

P9 requires an explicit **rehydration/snapshot path** whose behavior is:

- authenticated/private only;
- accepts P2 canonical current snapshot;
- preserves original observation/receive timestamps;
- does not make old data appear fresh;
- initializes the ephemeral Modbus image after sidecar/app restart;
- lets existing stale/missing policy determine what Metasys reads;
- never advances P1 energy;
- never writes historical RAW.

Exact internal endpoint/polling mechanism is implementation detail.

The wire FC04 interface is unchanged.

### 13.14 Freshness remains real

Hardening cannot make persistence recovery look like a new field observation.

Example:

```text
last physical observation = 10:00
restart                   = 10:30
```

After hydration the observation remains 10:00.

If existing freshness thresholds classify it stale/unavailable, Modbus must continue to behave accordingly.

Restart is not a freshness reset.

### 13.15 Base missing/stale behavior

Current base behavior is controlled by `MODBUS_MISSING_POLICY`.

Existing options:

**zero** — current default

- missing/stale requested base values read as 0;
- unavailable zero is indistinguishable from a legitimate physical zero.

**exception**

- if any register in the requested FC04 block is missing/stale, the entire request returns Modbus exception 04.

P9 does not change the default policy.

P1/P2 quality improvements remain internal unless an existing governed quality point already exposes them.

No hardening code may silently switch a commissioned customer from `zero` to `exception`.

### 13.16 FC04 exception behavior

The current server behavior remains:

- function code other than FC04 -> illegal function exception;
- malformed FC04 -> illegal data value/format behavior according to current bridge;
- out-of-range/unknown address -> illegal address exception;
- unavailable requested base value under `exception` policy -> exception 04.

The hardening introduces no write function codes.

Metasys remains read-only.

### 13.17 Extension quality/freshness behavior

Governed extension signals carry explicit quality.

The registry:

- computes STALE when a previously VALID signal exceeds its `staleMs`;
- rejects older observations under the same authority registry version;
- rejects lower authority-registry versions;
- validates engineering unit;
- marks non-finite/FLOAT32-overflow values INVALID;
- returns the configured quality code at the adjacent quality register.

P9 preserves those rules.

P2 hydration must not bypass them.

### 13.18 FLOAT32 boundary

P1/P2/P3 canonical values may use Float64/NUMERIC precision.

Before publication:

```text
canonical high precision
-> validate finite
-> validate representable in FLOAT32
-> encode FLOAT32
-> high-word-first registers
```

FLOAT32 is a transport representation only.

It is never written back as P1 lifetime authority.

Long-running lifetime counters will eventually have coarser FLOAT32 resolution as magnitude grows. P9 accepts this as part of the frozen wire representation; it does not solve it by changing existing addresses or units.

If field requirements later demand finer long-term Energy resolution, the solution must be an additive/versioned Modbus extension or separately approved contract change.

### 13.19 Calibration behavior

Existing CAL-01 wire behavior remains:

```text
raw current
-> Site Mapper calibration
-> effective current
-> derived power/energy
-> Modbus
```

The sidecar never applies a second calibration factor.

Calibration metadata/version is not encoded into the existing V/A/kW/kWh registers.

A calibration boundary affects future canonical measurements according to P1; it does not trigger replay of old history into Modbus.

### 13.20 Source-to-Unit-ID stability

`MODBUS_SOURCE_UNITS_JSON` remains explicit configuration.

The hardening must not derive Unit ID from:

- current topology;
- panel position;
- MQTT topic ordering;
- source discovery order;
- database row order.

For the customer contract, the approved QDF identity mapping remains 1/2/3.

Changing physical source hardware may require updating the approved source-to-unit mapping while preserving the customer's Unit ID identity; that change is operationally controlled and audited.

### 13.21 Point-layout normalization

The sidecar receives canonical breaker positions after Site Mapper resolves the real Acrel field format.

Supported internal layouts remain:

- `blocks-2x48`;
- `panels-4x24`.

This internal layout choice may not change the customer register ordinal:

```text
01-A .. 48-A
01-B .. 48-B
```

P1-P8 storage changes do not alter Acrel-to-client position normalization.

### 13.22 Projection authority

Metasys consumes Site Mapper projections, not raw protocol passthrough.

Existing extension semantics remain:

- rated current from commissioned configuration;
- input A/B V/I from accepted SNMP observations;
- input A/B power derived from coherent V/I;
- QDF totals from canonical operational projections;
- total Energy from durable Site Mapper energy;
- communication status from canonical source/feed health;
- alarm state/severity from canonical Alarm Engine occurrences.

P9 does not allow P6/P7/P8 storage lifecycle to change those authorities.

### 13.23 Registry pinning and customer contract

The bridge's persisted registry is part of operational compatibility.

Published points are immutable by current code.

Hardening rollout must preserve the existing pinned customer registry path/identity.

A new telemetry-storage release cannot reset the registry and republish different addresses under the same registry version.

Any additive future point requires normal registry versioning and customer acceptance.

### 13.24 Failure isolation

The existing architectural rule remains:

```text
accepted telemetry
├-> P1/P2/P3 persistence/state
└-> optional Modbus projection
```

A Modbus sidecar failure must not reject otherwise valid MQTT/SNMP telemetry.

A history/rollup/archive failure must not directly change a currently valid Modbus value.

A P6 retention action must not restart/reinitialize the sidecar as part of normal cleanup.

### 13.25 Retention independence test

For the same commissioned breaker/QDF:

1. capture current canonical P2 V/I/P/E;
2. capture FC04 bytes/decoded values;
3. retire one fully eligible RAW chunk under P6;
4. capture canonical P2 V/I/P/E again without new telemetry;
5. capture FC04 again using the same freshness-time reference;
6. compare.

Required:

```text
P1 lifetime unchanged
P2 current state unchanged
Modbus engineering values unchanged
wire addresses unchanged
wire encoding unchanged
```

Any difference caused solely by RAW retirement is a P9 failure.

Natural stale transition caused by elapsed wall-clock time is not treated as a retention-induced value change and must be controlled for in the test.

### 13.26 Restart compatibility test

Test independently:

**Site Mapper restart**

- P2 reloads durable current state;
- P1 reloads lifetime;
- projection repopulates/rehydrates sidecar;
- old timestamps remain old;
- FC04 follows the same stale/missing contract.

**Modbus sidecar restart**

- sidecar starts empty;
- private hydration/projection reconstructs it from P2;
- no Timescale RAW query is required;
- no Mongo telemetry query is required;
- no energy reintegration occurs.

**Timescale RAW retirement/restart**

- has no effect on current wire state beyond normal freshness progression.

### 13.27 Customer-wire regression artifact

Before and after hardening, produce a deterministic customer-wire regression artifact containing at least:

- Unit IDs;
- point labels;
- addresses;
- data types;
- register counts;
- engineering units;
- scaling;
- word order;
- function code;
- reserved ranges;
- extension quality slots/codes;
- registry version/hash;
- decoded sample tuples for representative breakers/totals.

The artifact is diffed.

For frozen points, expected diff is:

`NONE`

except for explicitly approved customer-contract corrections outside this hardening.

### 13.28 P9 acceptance scenarios

P9 is implementation-ready only if these scenarios have deterministic expected outcomes:

1. **Breaker map:** all 96 breaker addresses remain identical.
2. **Total map:** offsets 768/770/772/774 remain identical.
3. **Unit IDs:** QDF-2/4/5 remain 1/2/3.
4. **FC04:** remains the only customer read function.
5. **Power:** internal W still publishes as kW.
6. **Energy:** canonical lifetime publishes as kWh without Modbus-side integration.
7. **FLOAT32:** high-word-first encoding remains byte-for-byte compatible for the same value.
8. **Missing policy zero:** unavailable/stale base value remains zero.
9. **Missing policy exception:** request remains exception 04 when applicable.
10. **Extension registry:** published points remain immutable.
11. **Quality codes:** 0..5 meanings remain unchanged.
12. **Extension totals:** `legacyTotalMirror=false` prevents overwrite of base totals.
13. **Calibration:** factor is applied once before Modbus.
14. **P2 cutover:** extension `queryLatestEntities` backing source changes without wire change.
15. **RAW deletion:** does not change current FC04 result.
16. **Sidecar restart:** rehydrates from P2 without querying RAW history.
17. **Stale restart:** old durable state does not become fresh because of restart.
18. **Energy restart:** P1 lifetime does not reset and Modbus Energy does not return to zero due solely to process restart.
19. **Float overflow:** non-representable value is rejected/invalid, not wrapped.
20. **Source replacement:** approved source mapping preserves customer Unit ID.
21. **QDF extension Total Energy:** continues to represent durable Site Mapper-derived SNMP energy.
22. **Workbook compliance:** runtime/docs remain aligned to the approved `Modbus_TCP_v1.3.xlsx`; status points 1072/1075/1078 remain FLOAT32/two-register/no-units with the approved value codes.
23. **P6/P7/P8 operation:** archive, freeze and chunk drop have no direct Modbus side effects.
24. **Wire artifact diff:** frozen customer map has zero unapproved changes.

### 13.29 P9 frozen invariants

1. P1-P8 are internal hardening; the commissioned Modbus wire surface is stable.
2. Base offsets 0..775 are immutable.
3. Governed extension begins at 1024 and is additive/versioned.
4. Unit IDs, FC04, engineering units, scaling and word order do not change.
5. FLOAT32 remains output representation only.
6. Breaker Energy publishes P1 canonical lifetime; Modbus never integrates energy.
7. Base QDF Total Energy remains the complete unique-breaker lifetime sum under existing freshness/completeness rules.
8. Extension Total Energy remains durable Site Mapper-derived SNMP energy.
9. P2 Durable Current State becomes the internal recovery source; RAW history is not a current-value dependency.
10. Restart hydration preserves original timestamps and cannot fake freshness.
11. Current base missing/stale policy is preserved unless separately commissioned.
12. Existing extension quality codes/slots are preserved.
13. Current calibration is applied once upstream of Modbus.
14. Published registry points cannot be mutated by telemetry hardening.
15. RAW retirement cannot change current Metasys values.
16. The approved `Modbus_TCP_v1.3.xlsx` is the external authority; no hardening change may drift addresses, Unit IDs, FC04, FLOAT32/two-register encoding, units or approved status value codes.


## 14. P10 — Capacity Model

**P10 status:** planned/frozen for implementation design. The client infrastructure baseline is already frozen by the approved VM/appliance sizing contract; the mathematical model and measurement protocol are also frozen. Final Guardian destructive thresholds and contractual RAW-retention guarantees remain intentionally pending representative FIELD measurements.

P10 converts P1-P9 into an auditable storage-sizing model.

### 14.0 Existing client infrastructure baseline — FROZEN

The repository already contains an approved client VM/appliance sizing baseline in:

- `docs/release/client-vm-appliance.md`;
- `docs/release/client-delivery-field-commissioning-runbook.md`.

P10 does not replace that delivery requirement.

Current client request:

| Resource | Approved baseline |
| --- | ---: |
| Architecture | x86_64 / amd64 |
| CPU | **4 vCPU** |
| RAM | **16 GB** |
| Virtual disk | **200 GB SSD virtual, expandable** |
| Provisioning | thin when supported |
| OS | Ubuntu Server 24.04 LTS |

Storage expansion path:

`200 GB -> 500 GB -> 1 TB`

The 200 GB disk is a **minimum initial client provisioning baseline**, not a promise that all future history fits forever.

The approved pre-FIELD planning assumption is:

- expected clean appliance occupation: approximately 20-25 GB;
- working historical-growth estimate: **200 MB/day**;
- planning band: approximately **100-300 MB/day**;
- at a 200 GB disk and the existing 80% action threshold, approximately 135 GB remain for growth after the ~25 GB runtime allowance;
- at 200 MB/day, that represents about **675 days (~22 months)** before the 80% action threshold.

Those 675 days are a planning estimate, not a retention SLA. FIELD measurement replaces the estimate.

### 14.0.1 Existing VM storage operating policy

The client VM baseline already freezes these capacity-management thresholds:

| Filesystem usage | Client VM state | Required action |
| ---: | --- | --- |
| <70% | NORMAL | no capacity action |
| 70-79% | WARNING | review growth and expansion |
| 80-89% | ACTION | expand storage or execute the approved retention/archive plan |
| 90-94% | CRITICAL | immediate capacity intervention |
| >=95% | EMERGENCY | protect writes/services and recover capacity under operator control |

These percentages are **operational alert/escalation thresholds**, not automatic RAW deletion authorization.

In particular:

`80% ACTION != Guardian delete permission`

P6 destructive behavior still requires its own approved P10 capacity profile, P3/P5/P7/P8 eligibility and P11 acceptance gates.

To avoid naming collision:

- `VM NORMAL/WARNING/ACTION/CRITICAL/EMERGENCY` refers to the existing client appliance capacity policy;
- `Guardian LOW/HIGH/EMERGENCY` refers to the P6 control loop and is derived from measured absolute reserves.

The two may numerically coincide after FIELD certification, but P10 must not assume that they do.

### 14.1 Capacity questions

For each deployment, P10 must answer quantitatively:

- how many bytes/day each RAW dataset really grows;
- how many bytes/day/year permanent P1/P2/P3 structures grow;
- how much index, TOAST, WAL, temp and maintenance overhead exists;
- how much filesystem headroom must remain untouchable;
- how many RAW days can be guaranteed;
- what absolute-free-byte and percentage thresholds P6 must use;
- how long the installed disk supports the contractual permanent-history horizon;
- when storage expansion or external history is required.

The answer is based on measured deployment behavior plus an explicit safety factor. It validates the already-approved 200 GB initial baseline and determines when the client must expand to 500 GB or 1 TB; it does not retroactively invent a different minimum VM size without evidence and change control.

### 14.2 Finite disk versus permanent history

A finite disk cannot retain a positive-growth dataset for literally infinite time.

P3 permanent HOURLY/DAILY/MONTHLY means:

- P6 never deletes those tiers;
- they survive RAW retirement;
- they remain online for the contracted Site Mapper history horizon.

Every deployment therefore declares a PERMANENT_HISTORY_DESIGN_HORIZON_YEARS value.

The horizon is a customer/system-lifecycle **sizing horizon**, not an automatic expiry date. Reaching the horizon does not authorize deletion of P3 permanent tiers; capacity must be expanded, the contract renewed, or a separately approved historical-tier migration must occur before the horizon is exhausted.

If the actual contract requires truly unbounded retention, the architecture requires expandable storage, migration to a larger historical store, or another separately approved external/queryable tier. P10 does not silently add age-based deletion of P3 permanent history to make a finite disk appear infinite.

### 14.3 Known current workload shape

Current Site Mapper scope contains three QDF/BDFB units with 96 breaker circuits each:

3 x 96 = 288 canonical breaker circuits.

One telemetry_samples breaker row can carry V/I/P/E together. Therefore 1,152 logical V/I/P/E points do not imply 1,152 SQL rows per observation cycle.

Capacity is modeled from actual persisted rows and bytes.

The current reproducible LAB publisher behaves as follows:

- 24 breaker circuits per source batch;
- default batch interval: 5 seconds;
- 96 circuits rotate across 4 batches;
- one circuit is revisited about every 20 seconds.

If three BDFB sources ran exactly that LAB pattern:

3 sources x 24 breaker rows/batch x (86,400 / 5 batches/day)
= 1,244,160 telemetry_samples breaker rows/day.

Equivalent reference load:

- 14.4 breaker rows/second;
- 4,320 observations/circuit/day;
- about 454,118,400 breaker rows/year.

This is a LAB load/stress scenario, not a certified production cadence.

The current field BFDB contract states a nominal 5-minute publisher cadence. If that is the commissioned production profile, P10 must model storage from measured 5-minute field behavior rather than the 20-second LAB circuit revisit. The same profile must satisfy the P1 integration-gap gate; storage cadence and Energy cadence cannot be certified independently.

The current SNMP compose default is 30-second polling, but actual field feed count and cadence must be measured/configuration-certified separately.

### 14.4 P3 rollup row-count baseline

Ignoring extra provenance splits, 288 breaker identities produce approximately:

HOURLY:
- 6,912 rows/day;
- 2,522,880 rows/year.

DAILY:
- 288 rows/day;
- 105,120 rows/year.

MONTHLY:
- 3,456 rows/year.

Under the 20-second LAB circuit cadence, RAW-to-HOURLY row-count reduction is about 180x.

This is a row-count reduction only. It is not a byte-compression claim because P3 rollup rows are wider and retain statistics, quality, energy and provenance.

### 14.5 Capacity domains

P10 accounts separately for the operational filesystem and COLD archive.

Operational filesystem includes:

- Timescale/PostgreSQL data;
- RAW;
- P3 permanent rollups;
- P1/P2 state;
- indexes and TOAST;
- WAL;
- temp/checkpoint/maintenance workspace;
- Docker/runtime data sharing the same physical device;
- Mongo/other co-resident services, including SOURCE CAPTURE collections and their configured TTL/retention growth;
- logs;
- OS reserve.

COLD includes:

- P7 Parquet objects;
- archive manifests/catalog;
- replicated copies;
- staging where applicable.

COLD located on the same physical pressured disk is not counted as external reclaimed capacity.

### 14.6 Measure bytes, not guessed row width

P10 prohibits production sizing from an assumed bytes-per-row constant.

For each persisted dataset, measure over a representative steady-state interval:

- row-count delta;
- heap/table byte delta;
- index byte delta;
- TOAST byte delta;
- total relation byte delta;
- compressed chunk byte delta where enabled;
- filesystem used-byte delta;
- WAL generated;
- temp and maintenance peaks.

Required derived measurements include:

- rows_per_day;
- relation_bytes_per_day;
- index_bytes_per_day;
- filesystem_bytes_per_day;
- wal_bytes_per_day;
- peak_wal_bytes_per_hour;
- peak_temp_bytes.

PostgreSQL/Timescale relation-size information is diagnostic/accounting data. Filesystem available bytes remain the survival authority.

### 14.7 Measurement windows

At least three measurement classes are required.

Steady representative:
- minimum 24 continuous hours;
- normal source count/cadence;
- normal query/UI traffic.

Extended representative:
- preferably 7 days;
- captures daily variability, chunk behavior and maintenance.

Burst/worst expected:
- certified maximum source cadence/count;
- reconnect/backlog bursts;
- simultaneous polling/publication;
- rollup/finalization activity;
- representative history reads.

Capacity certification uses the worse relevant measured rate plus safety factor, not the smallest observed result.

### 14.8 Per-dataset growth model

For dataset i:

G_i = measured total persisted bytes growth / measurement duration.

Total persisted growth includes indexes and TOAST attributable to that dataset.

RAW growth:

G_RAW = sum of G_i for RAW-retirable datasets.

Permanent online growth:

G_PERM = G_HOURLY + G_DAILY + G_MONTHLY + G_AUDIT + other permanent growth.

P1/P2 state is mostly bounded by identity cardinality, but its physical size is still measured.

industrial_observations is modeled separately because P6 currently cannot retire it.

### 14.9 Physical write amplification

The same accepted telemetry may produce several physical representations:

- telemetry_samples;
- telemetry_entity_samples;
- industrial_observations where applicable;
- P1 energy-state writes;
- P2 Current State updates;
- P3 rollups;
- indexes;
- WAL.

P10 sizes physical persistence, not MQTT payload bytes.

An incoming X-KB source message is never assumed to cost only X KB on disk.

### 14.10 WAL and maintenance growth

WAL is not permanent historical storage but it consumes survival headroom.

Measure:

- steady WAL generation;
- peak WAL generation;
- checkpoint behavior;
- any replication/archive retention if introduced later;
- rollup/backfill effects.

Define G_WAL_PEAK as the measured peak WAL growth rate used for reserve calculations.

P10 also measures peak temporary/maintenance workspace rather than assuming VACUUM, index work, compression or checkpoint operations are free.

### 14.11 Permanent-history capacity

For contractual horizon H_years:

D_PERM(H) =
current permanent baseline
+ permanent bytes/year x H_years
+ permanent-growth safety factor.

If provenance/topology changes cause multiple segments in the same hour, the measured/forecast segmentation factor is included.

A deployment fails capacity certification when permanent history plus protected datasets plus mandatory reserves cannot fit even with RAW retention set to zero.

This prevents P6 from being blamed for a fundamentally undersized disk.

### 14.12 Minimum RAW-window capacity

Let:

- G_RAW_CERT = certified RAW growth bytes/day after safety factor;
- W_RAW = contractual minimum RAW days.

Then:

D_RAW_MIN = G_RAW_CERT x W_RAW.

The normal RAW guarantee is feasible only when the filesystem can simultaneously hold:

- D_RAW_MIN;
- D_PERM(H);
- all non-retirable/protected datasets;
- all operational reserves.

P6 emergency-window breach is for abnormal survival, not as a substitute for correct sizing.

### 14.13 Operational reserves

P10 sizes these categories explicitly:

- R_OS_DOCKER — OS, container runtime, logs and co-resident services;
- R_PG_MAINT — PostgreSQL/Timescale maintenance, checkpoint and temp workspace;
- R_WAL — peak WAL burst/retention reserve;
- R_INGEST — data arriving while Guardian detects, validates and reclaims;
- R_GUARDIAN — retirement/verification work area;
- R_ARCHIVE_STAGE — local archive staging when used;
- R_MIGRATION — temporary migration/backfill headroom;
- R_SAFETY — explicit uncertainty margin.

Migration-only reserve may disappear from steady-state thresholds after migration closes, but every future upgrade must prove it has temporary headroom before starting.

### 14.14 Guardian reaction reserve

Define:

- G_PEAK = worst certified total filesystem growth rate;
- T_REACTION = worst time from threshold crossing through detection, validation, required archive work and first successful reclaim;
- S_BURST = burst safety multiplier.

Then:

R_INGEST >= G_PEAK x T_REACTION x S_BURST.

HIGH can therefore never be set so close to full disk that PostgreSQL can exhaust the filesystem while Guardian is still performing the mandatory safe checks from P6/P7/P8.

### 14.15 Deriving absolute free-space thresholds

Define minimum survival reserve:

F_EMERGENCY_MIN =
R_OS_DOCKER
+ R_PG_MAINT
+ R_WAL
+ critical R_INGEST
+ R_SAFETY.

Define normal HIGH free-space requirement:

F_HIGH_MIN =
F_EMERGENCY_MIN
+ R_GUARDIAN
+ required R_ARCHIVE_STAGE
+ normal Guardian reaction reserve.

Define desired post-reclaim free space:

F_TARGET =
F_HIGH_MIN
+ hysteresis/reclaim buffer.

Required ordering:

F_TARGET > F_HIGH_MIN > F_EMERGENCY_MIN.

### 14.16 Deriving LOW/HIGH/EMERGENCY percentages

For physical filesystem capacity D_FS:

EMERGENCY_WATER_PERCENT =
100 x (1 - F_EMERGENCY_MIN / D_FS).

HIGH_WATER_PERCENT =
100 x (1 - F_HIGH_MIN / D_FS).

LOW_WATER_PERCENT =
100 x (1 - F_TARGET / D_FS).

This produces:

LOW < HIGH < EMERGENCY.

P6 still evaluates absolute free bytes at runtime, so a percentage can never permit the disk to fall below the required byte reserve.

### 14.17 Chunk-size effect

P8 chunk size influences reclaim responsiveness.

P10 measures the reclaimable RAW chunk-size distribution:

- minimum;
- median;
- p95;
- maximum.

The hysteresis target should be large enough that reclaiming one normal chunk does not immediately trigger another HIGH cycle.

Future chunk intervals may be tuned when measured behavior proves current chunks are too large/small, but no universal chunk interval is frozen.

### 14.18 Candidate disk sizing

For a candidate physical capacity D:

D_RAW_AVAILABLE =
D
- D_NONRETIRABLE_NOW
- D_PERM(H)
- F_TARGET.

Then:

RAW_GUARANTEED_DAYS =
floor(D_RAW_AVAILABLE / G_RAW_CERT),

when D_RAW_AVAILABLE is positive.

The final capacity report evaluates the customer-approved scaling path: **200 GB baseline, 500 GB next tier, and 1 TB high-retention/high-history tier**. P10 does not publish guaranteed RAW days for any tier until G_RAW_CERT, reserves and the permanent horizon are actually measured/approved.

### 14.19 GB versus GiB

All calculations use bytes canonically.

Reports distinguish:

- decimal GB/TB when quoting vendor device capacity;
- binary GiB/TiB where the OS/filesystem reports it.

No promise silently treats 1 TB as 1 TiB.

### 14.20 Nominal disk capacity is insufficient

Knowing only that a server has a nominal disk capacity cannot certify retention.

P10 also needs:

- actual filesystem containing the Timescale volume;
- filesystem total and available bytes;
- Mongo/Docker/OS use on the same physical device;
- current telemetry dataset size;
- partition/LVM/filesystem layout when relevant;
- current free space.

Therefore no threshold is derived merely from a statement such as "the server has a 1 TB disk".

### 14.21 Compression scenarios

If Timescale compression is introduced:

- measure uncompressed recent RAW;
- measure compressed RAW;
- measure compression/decompression operational overhead.

Measured compression ratio:

C_RAW = uncompressed bytes / compressed bytes.

Only a measured and certified compression policy may influence RAW sizing.

P10 does not assume any compression ratio from generic Timescale expectations.

Permanent rollup compression is measured independently.

### 14.22 COLD capacity

P7 storage is a separate budget.

For archive horizon H_archive:

D_COLD =
compressed archive growth
x H_archive
x replication factor
+ archive overhead.

Parquet/ZSTD ratio is measured on representative exported cohorts.

If COLD retention is indefinite, COLD also grows indefinitely and requires expandable capacity or a separate archive-retention contract.

Moving RAW to COLD does not make total information growth disappear.

### 14.23 Multi-site scaling

First-order row planning may use:

rows/day approximately =
source_count
x persisted_rows_per_source_batch
x batches_per_day.

But storage must be re-measured when any of these materially change:

- source profile;
- batch size;
- cadence;
- payload/schema shape;
- index set;
- calibration/provenance;
- topology segmentation frequency;
- PostgreSQL/Timescale version;
- compression;
- archive policy.

### 14.24 Capacity drift

Capacity is not a one-time spreadsheet.

Operational metrics retain:

- RAW bytes/day;
- rollup bytes/day;
- peak WAL;
- filesystem growth;
- current RAW horizon;
- forecast to HIGH/EMERGENCY;
- bytes reclaimed per chunk/cycle;
- COLD bytes/day where used.

Periodically compare modeled growth versus observed growth.

If observed growth materially exceeds the approved profile, capacity status becomes DRIFTED and thresholds/storage planning are recalculated before the RAW guarantee is endangered.

### 14.25 Capacity certification artifact

Before P6 ACTIVE, produce a versioned capacity report containing at least:

- deployment/storage-domain ID;
- physical capacity bytes;
- filesystem total/available;
- co-resident services;
- source/circuit counts;
- measured cadence;
- measurement dates/duration;
- row/day and byte/day by RAW table;
- index and TOAST growth;
- WAL steady/peak;
- rollup bytes/day/year;
- compression ratio if enabled;
- archive ratio if enabled;
- permanent-history design horizon;
- minimum RAW window;
- every reserve value;
- derived LOW/HIGH/EMERGENCY percentages and absolute-free-byte thresholds;
- candidate disk sizing table;
- guaranteed RAW days;
- annual permanent growth forecast;
- assumptions/safety factors;
- approval/version.

P6 consumes the approved capacity-profile version, not arbitrary destructive defaults.

### 14.26 Preliminary LAB reference

For load generation/UAT only:

- sources: 3;
- circuits/source: 96;
- breaker rows/source batch: 24;
- batch interval: 5 s;
- circuit revisit interval: about 20 s;
- RAW breaker rows: 1,244,160/day;
- HOURLY breaker rows: 6,912/day plus provenance splits;
- RAW-to-HOURLY row-count reduction: about 180x.

No bytes/day or retention promise follows from the 180x figure until actual database/filesystem measurements exist.

### 14.27 Threshold activation

P6 destructive thresholds remain unapproved until a P10 capacity report is certified.

Safe initial state:

Guardian mode = OBSERVE.

Lab/provisional thresholds may be used for controlled tests, but ACTIVE requires a deployment-specific approved profile.

### 14.28 Storage upgrade trigger

P10 identifies a capacity-upgrade trigger before EMERGENCY.

Examples:

- permanent-history projection no longer fits the design horizon plus reserves;
- observed RAW growth reduces contractual RAW window;
- HIGH events become too frequent;
- archive staging cannot complete safely;
- capacity forecast reaches the procurement/installation lead-time boundary.

The exact operational lead time is customer/deployment policy.

Expansion must begin while the system is healthy, not after EMERGENCY.

### 14.29 P10 acceptance scenarios

P10 is implementation-ready only if these scenarios have deterministic expected outcomes:

1. Same point count at higher cadence produces proportionally greater row/day pressure.
2. Four metrics stored in one breaker row are not incorrectly counted as four SQL rows.
3. All duplicate physical persistence paths and indexes are counted.
4. A 24-hour measurement produces reproducible row/byte deltas.
5. A 7-day measurement captures chunk and maintenance variability.
6. Burst certification uses worst expected growth, not steady minimum.
7. WAL reserve prevents HIGH from starving PostgreSQL.
8. Ingest during Guardian reaction fits reserved headroom.
9. Candidate 200 GB / 500 GB / 1 TB profiles become calculable after measurements and map directly to the approved client scaling path.
10. Disk too small for permanent history fails certification even with zero RAW.
11. Only measured compression ratios affect guarantees.
12. Same-disk COLD is not counted as external reclaimed storage.
13. Indefinite archive reports continuing COLD growth.
14. Provenance split growth is reflected by measurements.
15. Co-resident Mongo/OS/Docker consumption affects filesystem reserves.
16. GB/GiB distinction does not overstate capacity.
17. Growth drift triggers profile recalculation before contract breach.
18. Derived thresholds always satisfy LOW < HIGH < EMERGENCY.
19. Absolute free-space rules can override percentages.
20. P6 ACTIVE is impossible without approved P10 profile.

### 14.30 P10 frozen invariants

1. The client provisioning baseline is 4 vCPU / 16 GB / 200 GB SSD expandable with a 200 -> 500 -> 1 TB storage path; no production retention guarantee is inferred from that baseline alone.
2. Filesystem available bytes remain the survival authority.
3. Capacity includes every physical persistence representation, index and relevant WAL/workspace.
4. LAB cadence is a repeatable load scenario, not field truth.
5. Permanent history has an explicit contractual design horizon; finite storage cannot guarantee mathematically infinite positive-growth history.
6. P6 never silently deletes permanent tiers to rescue an undersized capacity model.
7. Minimum RAW capacity equals certified RAW growth times the contractual window.
8. LOW/HIGH/EMERGENCY derive from absolute reserves and physical capacity.
9. Peak ingest and Guardian reaction time are part of HIGH-water headroom.
10. Compression ratios are measured, never assumed.
11. COLD is planned separately from operational storage.
12. Disk-size tables publish guaranteed RAW days only after real measurements.
13. Capacity profile is versioned and continuously reconciled with observed growth.
14. P6 ACTIVE requires an approved P10 capacity profile; until then the existing 70/80/90/95 VM thresholds remain monitoring/escalation policy only and Guardian stays OBSERVE/DRY_RUN.


## 15. P11 — Acceptance Gates

**P11 status:** planned/frozen for implementation design. P11 defines the certification contract for enabling the hardening. Passing application tests alone is insufficient; destructive RAW retirement remains disabled until every blocking gate applicable to the deployment has objective evidence.

### 15.1 Certification states

The hardening progresses through these certification states:

```text
NOT_READY
  -> SHADOW_CERTIFIED
  -> READ_PRIMARY_CERTIFIED
  -> RETENTION_DRY_RUN_CERTIFIED
  -> ACTIVE_RETENTION_CERTIFIED
```

**NOT_READY**

Implementation exists or is under development, but one or more mandatory semantic/data gates have not passed.

**SHADOW_CERTIFIED**

- P1/P2/P3 structures are populated in shadow;
- legacy path remains primary;
- old/new comparisons are running;
- no destructive retention is allowed.

**READ_PRIMARY_CERTIFIED**

- P2/P4 new read paths are primary;
- migration/backfill/reconciliation gates pass for the certified range;
- legacy RAW still exists for rollback.

**RETENTION_DRY_RUN_CERTIFIED**

- P6 Guardian can evaluate pressure/candidates/gates correctly;
- P7/P8 lifecycle/archive behavior is validated;
- DRY_RUN produces correct retirement plans;
- no RAW is deleted.

**ACTIVE_RETENTION_CERTIFIED**

- destructive lab/UAT retention gates pass;
- P9 wire compatibility passes;
- P10 capacity profile is approved;
- Guardian ACTIVE may be enabled for certified datasets/ranges only.

### 15.2 Gate severities

Every gate has one of three severities.

**ACTIVE BLOCKER**

Failure prevents P6 ACTIVE and any RAW destruction.

**RELEASE BLOCKER**

Failure prevents production release of the hardening even when the failed condition is not directly destructive.

**CONDITIONAL**

Required only when the corresponding feature/policy is enabled, for example COLD policy REQUIRED.

No ACTIVE BLOCKER may be waived by a runtime flag.

An unresolved ACTIVE BLOCKER may be explicitly documented as an accepted limitation only by keeping Guardian in OBSERVE/DRY_RUN; it does not become a PASS.

### 15.3 Result states

Each gate result is one of:

- `PASS`;
- `FAIL`;
- `BLOCKED` — test could not be executed because a prerequisite/environment is missing;
- `NOT_APPLICABLE` — only where the gate's applicability rule explicitly permits it.

`BLOCKED` is not PASS.

`NOT_APPLICABLE` requires recorded rationale.

### 15.4 Acceptance evidence bundle

Every certification run produces a durable evidence bundle containing at least:

- `acceptance_run_id`;
- Git commit SHA;
- schema/migration version;
- PostgreSQL version;
- Timescale extension/image version;
- Guardian version;
- P10 capacity-profile ID/version;
- P7 archive-profile ID when applicable;
- environment/site ID;
- UTC start/end timestamps;
- exact test/gate IDs executed;
- commands or harness versions;
- machine-readable results;
- before/after fingerprints/checksums where applicable;
- relevant row counts/ranges;
- Modbus registry/hash and customer contract version;
- failure logs;
- operator/automation identity;
- final certification state.

A screenshot alone is never sufficient evidence for a destructive-retention gate.

### 15.5 Existing regression baseline that must continue to pass

The implementation must retain and extend the current repository regression baseline rather than replacing it.

Existing useful evidence includes:

- `infra/telemetry-store/snmp_atomic_integration.py`
  - transaction rollback;
  - exact replay/idempotency;
  - conflicting replay/tamper;
  - concurrent replica serialization;
  - monotonic/out-of-order rejection.
- `infra/telemetry-store/test_entity_history.py`
  - legacy history-window behavior;
  - latest-entity independent points;
  - bounded SNMP trapezoidal energy;
  - durable SNMP energy read without history scan.
- `infra/modbus-tcp/server.test.mjs`
  - 96-position map;
  - FC04;
  - FLOAT32 order;
  - kW conversion;
  - source isolation;
  - stale/missing behavior;
  - QDF total registers;
  - v1.3 extension status encoding.
- `infra/modbus-tcp/point-registry.test.mjs`
  - immutable registry;
  - quality codes;
  - stale/invalid/zero semantics;
  - FC04 base + extension.
- `scripts/operations/verify-modbus-v1-3-contract.mjs`
  - Unit IDs;
  - 1,164 base points;
  - exact base/extension addresses;
  - FLOAT32;
  - FC04;
  - workbook contract metadata.
- `scripts/operations/certify-modbus-cb01.mjs`
  - live FC04 tuple against recent accepted breaker telemetry.

P11 adds new hardening-specific tests around these existing contracts.

### 15.6 Test environments

Certification uses distinct environments.

**UNIT/CI**

- deterministic pure/domain tests;
- no production data;
- validates transition algebra, merge algebra, query planning and wire encoding.

**INTEGRATION**

- disposable PostgreSQL/Timescale;
- real transactions/chunks/rollups;
- injected duplicates, gaps, crashes and concurrency.

**MIGRATION SHADOW**

- copy/snapshot or authorized representative retained telemetry;
- backfill and legacy/new reconciliation;
- no RAW deletion.

**DESTRUCTIVE LAB**

- disposable dataset/storage;
- real chunk retirement;
- simulated HIGH/EMERGENCY pressure;
- archive/restore drills;
- never production-only evidence.

**FIELD/UAT**

- commissioned field identities/configuration;
- read-only/controlled operational validation;
- customer/OT wire contract;
- no destructive test against irreplaceable field RAW unless an explicitly approved disposable range/environment is provided.

### 15.7 P1 — Canonical Energy gates

| ID | Gate | Expected result | Severity |
| --- | --- | --- | --- |
| E-01 | First valid sample | Establishes anchor; lifetime does not gain a fabricated prior interval | ACTIVE BLOCKER |
| E-02 | Normal valid interval | Trapezoidal delta is added exactly once using actual integration timestamps | ACTIVE BLOCKER |
| E-03 | Exact replay | Second delivery changes neither lifetime nor interval count | ACTIVE BLOCKER |
| E-04 | Conflicting replay | Conflict/tamper is raised; lifetime/cursor unchanged | ACTIVE BLOCKER |
| E-05 | Out-of-order event | Cannot move integration cursor or lifetime backward/forward | ACTIVE BLOCKER |
| E-06 | Gap greater than profile max | No consumption is invented; gap/coverage loss recorded; new sample re-anchors | ACTIVE BLOCKER |
| E-07 | Invalid/missing V or I | No interval bridged across invalid anchor | ACTIVE BLOCKER |
| E-08 | Explicit valid zero | Zero remains valid and participates in integration semantics | RELEASE BLOCKER |
| E-09 | Calibration boundary | No cross-calibration trapezoid; lifetime remains continuous | ACTIVE BLOCKER |
| E-10 | Source replacement | New epoch/source anchor; lifetime not reset or double-counted | ACTIVE BLOCKER |
| E-11 | Process restart | Durable lifetime and anchor restore exactly | ACTIVE BLOCKER |
| E-12 | Missing durable state with prior history | State becomes reconciliation-required; no silent zero | ACTIVE BLOCKER |
| E-13 | Concurrent ingestion | Serialized result equals one canonical ordered stream | ACTIVE BLOCKER |
| E-14 | Future authority failover if enabled | Exactly one active authority; no overlap/double count | CONDITIONAL |
| E-15 | Future meter reset/rollover if enabled | Logical lifetime remains non-decreasing via epoch/offset | CONDITIONAL |
| E-16 | Production cadence/profile | `max_integration_gap` covers certified expected inter-arrival+jitter or Energy is explicitly unavailable; nominal 5-minute BFDB cannot be certified with an unexamined 120 s default | ACTIVE BLOCKER |
| E-17 | MQTT crash between capture and canonical commit | Durable projection work survives; retry applies P1/P2 exactly once | ACTIVE BLOCKER |
| E-18 | Energy identity continuity transfer | replacement carries lifetime only with explicit same-service continuity; repurposed circuit gets a new energy identity | ACTIVE BLOCKER |

Numeric evidence must compare expected delta to canonical persisted delta/lifetime using an explicitly recorded Float64/NUMERIC tolerance, not a business percentage such as +/-5%.

### 15.8 P2 — Durable Current State gates

| ID | Gate | Expected result | Severity |
| --- | --- | --- | --- |
| C-01 | Normal current update | Durable Current State and runtime cache converge | ACTIVE BLOCKER |
| C-02 | Partial packet | Omitted metrics keep independent prior values/timestamps | RELEASE BLOCKER |
| C-03 | Older packet | Cannot roll a current metric backward | ACTIVE BLOCKER |
| C-04 | Explicit invalid newer metric | Old numeric value is not exposed as currently VALID | RELEASE BLOCKER |
| C-05 | Valid zero | Zero remains VALID while fresh | RELEASE BLOCKER |
| C-06 | App restart | Current state hydrates without historical RAW query | ACTIVE BLOCKER |
| C-07 | Long restart/outage | Original timestamps survive and correctly become STALE/OFFLINE | ACTIVE BLOCKER |
| C-08 | Delete eligible RAW | Current values/timestamps remain unchanged | ACTIVE BLOCKER |
| C-09 | History store unavailable | Already-persisted current state remains readable | ACTIVE BLOCKER |
| C-10 | Current-state store unavailable | Explicit degraded fault; no silent old-history fallback | ACTIVE BLOCKER |
| C-11 | Breaker topology move | Stable breaker current follows identity; historical parent is unchanged | RELEASE BLOCKER |
| C-12 | Breaker replacement | New identity does not inherit old current state implicitly | ACTIVE BLOCKER |
| C-13 | Energy projection | P2 Energy exactly reflects committed P1 lifetime; no independent integration | ACTIVE BLOCKER |
| C-14 | Guardian pressure | Current State tables are never selected as retirement candidates | ACTIVE BLOCKER |
| C-15 | Baseline pending | V/I/P may remain current, but Energy is unavailable/reconciliation-required and never silently `0 kWh` until P1 baseline is certified | ACTIVE BLOCKER |
| C-16 | Projection backlog | captured-but-undelivered MQTT events replay into P1/P2 without losing ordering or scanning ordinary history | ACTIVE BLOCKER |

### 15.9 P3 — Permanent Rollup gates

| ID | Gate | Expected result | Severity |
| --- | --- | --- | --- |
| R-01 | Stable signal | first=last=min=max=avg; variance approximately zero | RELEASE BLOCKER |
| R-02 | Variable signal | min/max/stddev preserve intra-bucket variation | RELEASE BLOCKER |
| R-03 | Unequal hourly counts | DAILY avg uses merged counts/sums, never AVG(hourly avg) | ACTIVE BLOCKER |
| R-04 | Statistical composition | HOURLY -> DAILY -> MONTHLY moments reconcile | ACTIVE BLOCKER |
| R-05 | Energy boundary crossing | Interval is split at UTC boundary; pieces sum to original delta | ACTIVE BLOCKER |
| R-06 | Gap | covered_seconds/gap evidence preserved; missing not reported as measured zero | ACTIVE BLOCKER |
| R-07 | Calibration/source/epoch boundary | Separate provenance segment; incompatible evidence not silently merged | ACTIVE BLOCKER |
| R-08 | Topology move inside bucket | Historical parent segments remain attributable | ACTIVE BLOCKER |
| R-09 | Energy reconciliation | lifetime_end = lifetime_start + accepted delta + explicit adjustment within numeric tolerance | ACTIVE BLOCKER |
| R-10 | HOURLY persistence | Old period retains first/last/min/max/avg/stddev/count/quality/energy after RAW deletion | ACTIVE BLOCKER |
| R-11 | QDF E1 certified aggregate | Eligibility/feeds/energy remain reproducible after underlying RAW deletion | ACTIVE BLOCKER |
| R-12 | Late after FROZEN | Frozen history is not silently mutated | ACTIVE BLOCKER |
| R-13 | No fabricated detail | Deleted 5-minute RAW is not recreated as fake sub-hour points | RELEASE BLOCKER |

### 15.10 P4 — Historical Query gates

| ID | Gate | Expected result | Severity |
| --- | --- | --- | --- |
| Q-01 | 24h all RAW | Fine response with truthful tier/resolution metadata | RELEASE BLOCKER |
| Q-02 | 24h crosses retired RAW | One consistent HOURLY response, not mixed fake density | ACTIVE BLOCKER |
| Q-03 | RAW/HOURLY seam | No duplicate/missing bucket and no energy double count | ACTIVE BLOCKER |
| Q-04 | 7d / 15d | Compatibility behavior remains functional | RELEASE BLOCKER |
| Q-05 | 1M | Hourly or daily selected by budget and reported honestly | RELEASE BLOCKER |
| Q-06 | 1Y | DAILY works without RAW | RELEASE BLOCKER |
| Q-07 | Arbitrary multi-year | AUTO selects finest valid resolution within point budget | RELEASE BLOCKER |
| Q-08 | Explicit too-fine request | Resolution unavailable/degraded; no interpolation | ACTIVE BLOCKER |
| Q-09 | Partial coarse boundaries | Exactness flag false; no false exact partial energy | ACTIVE BLOCKER |
| Q-10 | Known gap | Gap remains gap, not zero | ACTIVE BLOCKER |
| Q-11 | Historical topology | Parent attribution uses historical provenance | ACTIVE BLOCKER |
| Q-12 | COLD present/offline | Normal online query does not depend on COLD | RELEASE BLOCKER |
| Q-13 | Before/after RAW retirement | Same query is semantically equivalent at permanent supported resolution | ACTIVE BLOCKER |
| Q-14 | Migration not ready | HISTORY_NOT_READY/explicit fault instead of misleading partial truth | ACTIVE BLOCKER |

### 15.11 P5 — Migration and Backfill gates

| ID | Gate | Expected result | Severity |
| --- | --- | --- | --- |
| M-01 | T0 cutover | pre-T0 backfill and post-T0 native writes do not overlap/double-count | ACTIVE BLOCKER |
| M-02 | Migration restart | Resume from durable watermark without duplicate target rows | ACTIVE BLOCKER |
| M-03 | Same run rerun | Idempotent result | ACTIVE BLOCKER |
| M-04 | Insufficient disk headroom | Migration refuses destructive shortcut and stops safely | ACTIVE BLOCKER |
| M-05 | P2 seed | Original metric timestamps preserved | RELEASE BLOCKER |
| M-06 | BFDB lifetime provenance | Only explicitly Site Mapper-derived/proven evidence promoted | ACTIVE BLOCKER |
| M-07 | Numeric legacy energy without provenance | Not silently adopted as canonical lifetime | ACTIVE BLOCKER |
| M-08 | SNMP durable baseline | Promoted/cross-validated without second integration | ACTIVE BLOCKER |
| M-09 | Legacy energy reset | Detected; reconstructed/segmented or reconciliation-required | ACTIVE BLOCKER |
| M-10 | Historical calibration | Recorded values preserved; current calibration not projected backward | ACTIVE BLOCKER |
| M-11 | Historical topology | Backfill does not rewrite old parent IDs | ACTIVE BLOCKER |
| M-12 | Unknown identity | Stays ambiguous/non-certified | ACTIVE BLOCKER |
| M-13 | HOURLY backfill | Deterministic/reconciled against selected RAW periods | ACTIVE BLOCKER |
| M-14 | DAILY/MONTHLY composition | Matches direct validation within defined tolerance | ACTIVE BLOCKER |
| M-15 | New-read shadow | Legacy vs router agree at same resolution within gate-specific tolerances | ACTIVE BLOCKER |
| M-16 | Read cutover rollback | Legacy read path can be restored before RAW retirement | RELEASE BLOCKER |
| M-17 | End of P5 | RAW row/chunk count proves no destructive deletion occurred | ACTIVE BLOCKER |
| M-18 | T0 baseline-pending bridge | post-T0 deltas are preserved exactly once and atomically attached to the certified baseline; no silent-zero lifetime | ACTIVE BLOCKER |
| M-19 | SOURCE CAPTURE TTL | TTL/earliest expiry is inventoried; REQUIRED full-envelope evidence is archived before expiry or migration cannot claim full-fidelity preservation | ACTIVE BLOCKER |
| M-20 | Canonical projection backlog | required source/range backlog is zero/reconciled before VERIFY/FREEZE | ACTIVE BLOCKER |

### 15.12 P6 — Storage Guardian gates

| ID | Gate | Expected result | Severity |
| --- | --- | --- | --- |
| G-01 | NORMAL | No destructive action | ACTIVE BLOCKER |
| G-02 | HIGH + eligible RAW | Oldest eligible chunks retire toward LOW/TARGET | ACTIVE BLOCKER |
| G-03 | HIGH + no eligible RAW | BLOCKED/alarm; no deletion | ACTIVE BLOCKER |
| G-04 | EMERGENCY + safe old RAW | Accelerated safe retirement within configured bounds | ACTIVE BLOCKER |
| G-05 | EMERGENCY inside minimum RAW window | Only approved RAW-window breach; permanent representation still required; critical audit | ACTIVE BLOCKER |
| G-06 | Unfrozen/protected range | Never selected | ACTIVE BLOCKER |
| G-07 | Partially protected physical chunk | Whole chunk remains | ACTIVE BLOCKER |
| G-08 | Unknown dataset | Protected by default | ACTIVE BLOCKER |
| G-09 | industrial_observations | Protected under current contract | ACTIVE BLOCKER |
| G-10 | Manual hold | Excludes candidate | ACTIVE BLOCKER |
| G-11 | Two Guardian instances | Single destructive leader only | ACTIVE BLOCKER |
| G-12 | Crash after retirement intent | Actual chunk state reconciled before retry | ACTIVE BLOCKER |
| G-13 | Capacity probe unavailable | No destructive action | ACTIVE BLOCKER |
| G-14 | DB/metadata health unavailable | Fail closed | ACTIVE BLOCKER |
| G-15 | Post-drop P4/P1/P2 verification failure | Further retirement stops immediately | ACTIVE BLOCKER |
| G-16 | Live ingest degrades | Guardian yields/pauses | RELEASE BLOCKER |
| G-17 | LOW/TARGET reached | Loop stops; hysteresis works | ACTIVE BLOCKER |
| G-18 | Cycle cap reached above HIGH | Exits safely and resumes later | RELEASE BLOCKER |
| G-19 | Audit | Every destructive action has intent/result and before/after storage evidence | ACTIVE BLOCKER |
| G-20 | Projection backlog | Guardian refuses a cohort with captured-but-uncommitted canonical projection work | ACTIVE BLOCKER |
| G-21 | Non-contiguous retirement | leapfrog is blocked unless P8 proves exact-range refresh exclusion; no refresh window crosses a dropped hole | ACTIVE BLOCKER |

### 15.13 P7 — COLD Archive gates

These gates are conditional on archive policy.

| ID | Gate | Expected result | Severity |
| --- | --- | --- | --- |
| A-01 | Policy NONE | No archive gate required for otherwise eligible RAW | CONDITIONAL |
| A-02 | Policy OPTIONAL failure | Failure recorded; may retire only because policy is truly OPTIONAL | CONDITIONAL |
| A-03 | Policy REQUIRED backend unavailable | RAW retained | ACTIVE BLOCKER when REQUIRED |
| A-04 | Required target on same operational disk | Not accepted as final REQUIRED archive | ACTIVE BLOCKER when REQUIRED |
| A-05 | Object readback checksum | Final stored bytes SHA-256 matches manifest | ACTIVE BLOCKER when REQUIRED |
| A-06 | Parquet schema/footer | Readable and expected schema/version present | ACTIVE BLOCKER when REQUIRED |
| A-07 | Row count/range | Equals frozen source cohort | ACTIVE BLOCKER when REQUIRED |
| A-08 | Content probes | Deterministic rows/JSON/provenance match source | ACTIVE BLOCKER when REQUIRED |
| A-09 | Catalog commit failure | RAW remains until archive is reconciled VERIFIED/COMMITTED | ACTIVE BLOCKER when REQUIRED |
| A-10 | Restore drill | Isolated restore/export path can read verified archive | RELEASE BLOCKER when REQUIRED |
| A-11 | Rehydration isolation | Does not change P1/P2/LIVE/Modbus | ACTIVE BLOCKER when rehydration is enabled |
| A-12 | Archive later offline | Current/Lifetime/P4 permanent history remain operational | RELEASE BLOCKER |
| A-13 | Staging low disk | Archive refuses before exhausting operational filesystem | ACTIVE BLOCKER when local staging is used |
| A-14 | SOURCE CAPTURE REQUIRED | original envelope archive is exported/read back before Mongo TTL expiry; Timescale canonical rows alone do not satisfy full-envelope policy | ACTIVE BLOCKER when SOURCE CAPTURE is REQUIRED |
| A-15 | Archive commit | VERIFIED object with failed/missing final catalog commit does not satisfy REQUIRED policy; only COMMITTED does | ACTIVE BLOCKER when REQUIRED |

### 15.14 P8 — Timescale Lifecycle gates

| ID | Gate | Expected result | Severity |
| --- | --- | --- | --- |
| T-01 | OPEN bucket | Refresh allowed; RAW protected | ACTIVE BLOCKER |
| T-02 | FINALIZED bucket | Controlled refresh possible; RAW protected | RELEASE BLOCKER |
| T-03 | VERIFIED not FROZEN | RAW still protected | ACTIVE BLOCKER |
| T-04 | FROZEN range | Normal automatic/manual refresh excluded | ACTIVE BLOCKER |
| T-05 | RAW_DROPPED range | Later scheduled refresh cannot erase permanent rollup | ACTIVE BLOCKER |
| T-06 | Open-ended refresh policy | Detected/rejected; Guardian ACTIVE pauses | ACTIVE BLOCKER |
| T-07 | Manual refresh over dropped range | Rejected by lifecycle guard | ACTIVE BLOCKER |
| T-08 | Lower-tier dependency incomplete | DAILY/MONTHLY cannot freeze | ACTIVE BLOCKER |
| T-09 | Refresh job failure | Watermark stops and RAW remains | ACTIVE BLOCKER |
| T-10 | Policy drift | Safety becomes DEGRADED; P6 ACTIVE pauses | ACTIVE BLOCKER |
| T-11 | Drop ordering | Refresh exclusion verified before destructive drop | ACTIVE BLOCKER |
| T-12 | DB restore | Guardian returns to OBSERVE until lifecycle reconciliation passes | ACTIVE BLOCKER |
| T-13 | Timescale version | Exact PostgreSQL/Timescale version pinned and lifecycle UAT passed | RELEASE BLOCKER |
| T-14 | industrial_observations | No destructive policy applied | ACTIVE BLOCKER |
| T-15 | Refresh holes | every FROZEN/RAW_DROPPED range is excluded; rolling frontier cannot cross a non-contiguous dropped hole | ACTIVE BLOCKER |

### 15.15 P9 — Modbus / Metasys gates

| ID | Gate | Expected result | Severity |
| --- | --- | --- | --- |
| B-01 | Base register map | 96 breaker offsets + totals remain byte/address compatible | RELEASE BLOCKER |
| B-02 | Unit IDs | QDF-2/4/5 remain 1/2/3 | RELEASE BLOCKER |
| B-03 | FC04/read-only | No customer wire write path introduced | RELEASE BLOCKER |
| B-04 | FLOAT32 | Same value produces same high-word-first bytes | RELEASE BLOCKER |
| B-05 | kW conversion | Internal W publishes W/1000 | RELEASE BLOCKER |
| B-06 | Breaker Energy | Publishes P1 lifetime; Modbus does not integrate | ACTIVE BLOCKER |
| B-07 | Base total Energy | Complete unique-breaker lifetime sum remains at 774 | RELEASE BLOCKER |
| B-08 | Extension Total Energy | Durable Site Mapper SNMP energy remains at 1069 | RELEASE BLOCKER |
| B-09 | Missing zero policy | Existing zero behavior unchanged when configured | RELEASE BLOCKER |
| B-10 | Exception policy | Existing exception-04 behavior unchanged when configured | RELEASE BLOCKER |
| B-11 | Quality codes | 0..5 semantics unchanged | RELEASE BLOCKER |
| B-12 | Registry immutability | Published points cannot drift under same version | RELEASE BLOCKER |
| B-13 | Calibration | Exactly one upstream calibration; no sidecar factor | RELEASE BLOCKER |
| B-14 | Sidecar restart hydration | Rebuilds from P2 without RAW/history scan and without fake freshness | ACTIVE BLOCKER |
| B-15 | RAW retirement | FC04 values unchanged solely due to RAW drop | ACTIVE BLOCKER |
| B-16 | Wire regression artifact | Frozen map diff has zero unapproved changes | RELEASE BLOCKER |
| B-17 | v1.3 workbook compliance | Runtime/docs match the approved `Modbus_TCP_v1.3.xlsx`: status points 1072/1075/1078 are FLOAT32/two-register/no-units with the workbook value codes; zero unapproved drift | RELEASE BLOCKER |

Existing `verify-modbus-v1-3-contract.mjs`, Modbus unit tests and field/read-only certification scripts are retained as part of B-01..B-17 evidence.

### 15.16 P10 — Capacity gates

| ID | Gate | Expected result | Severity |
| --- | --- | --- | --- |
| K-01 | 24h representative measurement | Reproducible row/byte/WAL growth measured | ACTIVE BLOCKER |
| K-02 | Extended representative measurement | Chunk/maintenance variability captured | RELEASE BLOCKER |
| K-03 | Burst/worst test | Peak certified growth measured | ACTIVE BLOCKER |
| K-04 | Permanent history fit | Design horizon + protected data + reserves fit even before RAW guarantee | ACTIVE BLOCKER |
| K-05 | RAW guarantee | Certified G_RAW x minimum RAW window fits | ACTIVE BLOCKER |
| K-06 | Reaction reserve | HIGH leaves room for Guardian/archive/ingest reaction | ACTIVE BLOCKER |
| K-07 | Threshold derivation | LOW < HIGH < EMERGENCY and absolute-free-byte guards proven | ACTIVE BLOCKER |
| K-08 | Compression | Only measured ratio used if enabled | RELEASE BLOCKER |
| K-09 | GB/GiB | Capacity report uses canonical bytes and does not overstate disk | RELEASE BLOCKER |
| K-10 | Capacity profile | Versioned/approved FIELD profile validates the 200 GB baseline or explicitly triggers the approved 500 GB / 1 TB expansion tier | ACTIVE BLOCKER |
| K-11 | Guardian mode before profile | Remains OBSERVE | ACTIVE BLOCKER |
| K-12 | Capacity drift | Observed growth can mark model DRIFTED and trigger recalculation/alarm | RELEASE BLOCKER |
| K-13 | SOURCE CAPTURE growth | Mongo capture/TTL and REQUIRED source-envelope archive growth are included in the storage profile rather than hidden from Timescale sizing | ACTIVE BLOCKER |

### 15.17 Cross-contract destructive certification

Before the **first production** CANONICAL RAW chunk can be retired, an end-to-end destructive certification in an approved disposable/staging/UAT environment must first prove the complete chain:

```text
accepted telemetry
-> durable SOURCE CAPTURE + canonical projection work where applicable
-> canonical projection backlog drained/idempotently committed
-> P1 lifetime
-> P2 current
-> P3 permanent rollup
-> P4 historical query
-> P5 verified/frozen watermark
-> P7 archive if required
-> P8 refresh exclusion
-> P6 retirement intent
-> actual RAW chunk drop
-> P4 old-history query still passes
-> P1 lifetime unchanged
-> P2 current unchanged
-> P9 Modbus unchanged
-> P6 retirement result/audit
```

This is the canonical **RAW RETIREMENT GOLDEN PATH**.

A unit test proving each component separately does not replace this end-to-end gate.

### 15.18 Golden-path before/after evidence

For the selected disposable historical cohort, capture BEFORE:

- exact physical RAW chunk/range;
- RAW row counts;
- P3 HOURLY/DAILY/MONTHLY fingerprints;
- P1 lifetime per selected identities;
- P2 current values/timestamps;
- P4 representative history query responses;
- Modbus FC04 representative decoded tuples;
- filesystem free/used bytes;
- archive manifest/checksum and COMMITTED catalog status when required;
- canonical projection backlog/cursor status;
- refresh policy/frontier/excluded ranges;
- lifecycle state.

Execute one approved retirement action.

Capture AFTER:

- chunk absence;
- permanent rollup fingerprints unchanged;
- P1 lifetime unchanged;
- P2 current unchanged;
- P4 responses semantically equivalent at supported permanent resolution;
- FC04 unchanged except natural freshness progression;
- lifecycle becomes RAW_DROPPED;
- filesystem re-measured;
- audit result committed.

Any unexplained mismatch is FAIL.

### 15.19 Historical query compatibility matrix

Before release, validate these user-visible ranges on representative identities/scopes:

| Query | Recent RAW available | RAW retired | Required result |
| --- | --- | --- | --- |
| 24h | fine/raw when fully available | hourly fallback if required | compatible + truthful resolution |
| 7d | hourly canonical response | hourly | compatible |
| 15d | hourly | hourly | compatible |
| 1M | hourly/daily by point budget | hourly/daily | compatible + metadata |
| 1Y | daily | daily | certified |
| from/to aligned | finest legal tier | permanent tier | correct |
| from/to partial coarse | exact if fine evidence exists | marked non-exact if only coarse survives | no fabricated precision |

For each query, verify missing/gaps remain gaps and Energy semantics are period-delta vs lifetime explicit.

### 15.20 Hierarchy/UI acceptance matrix

Retention hardening must be checked across every operational surface that consumes telemetry, not only the history API.

At minimum verify representative:

- breaker detail;
- panel table;
- Feed A/B presentation;
- BDFB/QDF screen;
- connection diagrams;
- Power Path;
- Workspace summaries;
- historical charts;
- QDF totals;
- Metasys/Modbus.

For each surface verify:

- V;
- effective/calibrated I;
- P;
- E semantic appropriate to the surface;
- missing/zero/stale behavior;
- no double counting;
- topology identity;
- restart recovery;
- result after RAW retirement where applicable.

UI layout styling is outside P11 unless the hardening changes the semantic value displayed.

### 15.21 Failure injection matrix

Certification must deliberately inject failures rather than only exercising happy paths.

Required injected conditions include:

- duplicate/replayed event;
- conflicting replay;
- out-of-order event;
- invalid V/I;
- >max-gap interval;
- calibration boundary;
- source replacement;
- process crash before commit;
- restart after commit;
- rollup job failure;
- migration/backfill interruption;
- archive backend unavailable;
- checksum mismatch;
- Guardian lock contention;
- storage probe unavailable;
- HIGH with no eligible chunk;
- accidental refresh-policy overlap;
- post-drop verification failure;
- Modbus sidecar restart;
- database restore/lifecycle mismatch.

The expected fail-safe behavior must itself PASS.

### 15.22 Data-destruction authorization boundary

The first production transition to Guardian ACTIVE requires an explicit recorded authorization referencing:

- successful P11 acceptance run;
- approved P10 capacity profile;
- certified dataset allowlist;
- minimum RAW window;
- archive policy;
- LOW/HIGH/EMERGENCY thresholds;
- emergency-window-breach setting;
- Guardian version;
- Timescale/PostgreSQL pinned version.

Without that authorization:

`Guardian remains OBSERVE/DRY_RUN.`

This authorization does not permit arbitrary manual deletion outside Guardian safety gates.

### 15.23 Production rollout order

Production rollout follows:

1. deploy additive P1/P2/P3 schema/runtime with Guardian OBSERVE;
2. dual-write/shadow;
3. execute P5 backfill;
4. certify P1/P2/P3;
5. enable P4 shadow;
6. switch P4/P2 reads primary;
7. soak with RAW intact;
8. certify P7 archive when required;
9. certify P8 lifecycle/refresh frontier;
10. approve P10 capacity profile;
11. run Guardian DRY_RUN under real metadata;
12. run destructive golden path in an approved disposable/staging/UAT environment;
13. complete P9 field/customer wire regression;
14. issue ACTIVE authorization;
15. enable ACTIVE for allowlisted ranges;
16. monitor first production retirement actions with heightened audit.

No rollout step is skipped because previous unit tests were green.

### 15.24 Immediate stop conditions after ACTIVE

Guardian ACTIVE is automatically paused when any of these occur:

- lifecycle policy drift;
- Timescale refresh job health invalidates freeze readiness;
- P4 post-drop verification failure;
- P1/P2 consistency failure;
- archive REQUIRED health failure affecting future candidates;
- capacity probe unavailable;
- capacity model marked DRIFTED beyond configured safe tolerance;
- Guardian audit ledger failure;
- unexpected dataset enters retirement scope;
- pinned database/Timescale version changes without recertification.

ACTIVE resumes only after the relevant gate is rerun successfully.

### 15.25 Release deliverables from P11

Hardening certification produces at least:

- acceptance matrix with gate ID/status/evidence reference;
- migration certification report from P5;
- capacity report from P10;
- Modbus wire regression report;
- archive verification report when applicable;
- lifecycle/Timescale policy report;
- Guardian DRY_RUN report;
- destructive golden-path report;
- unresolved exception list;
- final go/no-go decision.

These engineering artifacts may feed the client-facing System Validation Report/UAT package, but P11 itself is the engineering certification contract.

### 15.26 Final go/no-go rule

**GO — ACTIVE_RETENTION_CERTIFIED** requires:

- every applicable ACTIVE BLOCKER = PASS;
- every RELEASE BLOCKER = PASS;
- every CONDITIONAL required by enabled features = PASS;
- no unresolved P1/P2/P3/P4 semantic mismatch;
- no unapproved Modbus wire drift;
- approved capacity profile;
- approved destructive authorization.

Otherwise:

**NO-GO**

with Guardian remaining OBSERVE or DRY_RUN.

### 15.27 Minimum non-negotiable acceptance set

Regardless of optional features, these conditions can never be omitted:

1. duplicate samples do not double-count Energy;
2. out-of-order samples cannot corrupt lifetime/current state;
3. gaps do not invent consumption;
4. restart preserves P1 lifetime;
5. restart restores P2 Current State without making it fresh;
6. captured MQTT work survives crash-before-canonical-commit and replays exactly once;
7. calibration boundaries remain attributable;
8. CANONICAL RAW removal does not change Current State;
9. CANONICAL RAW removal does not change P1 lifetime;
10. CANONICAL RAW removal does not change Modbus/Metasys current values;
11. old historical queries remain available from permanent tiers;
12. hourly V/I/P statistics remain after CANONICAL RAW deletion;
13. hourly/daily/monthly Energy reconciles;
14. topology changes do not rewrite historical attribution;
15. Guardian never retires a range lacking verified permanent representation;
16. FROZEN/RAW_DROPPED history cannot be destroyed by a later Timescale refresh;
17. production Energy cadence/gap profile is certified;
18. REQUIRED SOURCE CAPTURE archive completes before its independent TTL expiry;
19. HIGH/LOW/EMERGENCY behavior preserves required absolute free-space reserves;
20. current 24h/7d/15d/1M behavior remains compatible;
21. 1Y/from-to behavior is certified before UI release;
22. Modbus frozen addresses/Unit IDs/FC04/FLOAT32/units remain unchanged;
23. P6 ACTIVE is impossible without an approved P10 capacity profile and P11 evidence bundle.

### 15.28 P11 frozen invariants

1. Green unit tests alone never authorize destructive retention.
2. Every destructive behavior has an integration/end-to-end gate.
3. BLOCKED is not PASS.
4. ACTIVE BLOCKERS cannot be bypassed by configuration.
5. Acceptance evidence is versioned and tied to exact code/schema/database/capacity profiles.
6. Legacy regression tests remain part of the baseline.
7. Failure injection is mandatory.
8. One RAW Retirement Golden Path must prove the complete P1-P10 chain.
9. Customer/OT Modbus compatibility is a release gate, not an assumption.
10. Capacity certification is a destructive-activation prerequisite.
11. Production ACTIVE requires explicit authorization after successful gates.
12. Any lifecycle/capacity/persistence drift can automatically revoke ACTIVE eligibility.
13. No destructive test is performed against irreplaceable production evidence merely to prove the mechanism.
14. The default fail-safe outcome of uncertainty is preserve RAW and stop retirement.

## 15A. Adversarial audit closure — 2026-12-02

The full P0-P11 plan was re-read adversarially against the current repository contracts/runtime. The audit identified and corrected these material gaps:

1. **Cross-store atomicity — CRITICAL / FIXED.** MQTT durable capture is Mongo-backed while canonical P1/P2 state is PostgreSQL-backed; no distributed transaction exists. The plan now requires capture-side transactional projection work plus idempotent PostgreSQL delivery/retry.
2. **T0 lifetime bootstrap order — CRITICAL / FIXED.** P2 Energy previously depended on a P1 baseline reconstructed later. M4/M5 are reordered and `BASELINE_PENDING` preserves post-T0 deltas without publishing silent zero.
3. **Field cadence vs 120 s gap — CRITICAL / FIXED.** The current field contract states nominal 5-minute BFDB cadence; legacy 120 s cannot certify that profile. Cadence+jitter versus integration-gap is now an ACTIVE blocker.
4. **SOURCE CAPTURE vs CANONICAL RAW — CRITICAL / FIXED.** Timescale canonical history, Mongo original-envelope capture and `industrial_observations` are distinct. Required full-envelope COLD must archive the actual capture before its independent TTL expires.
5. **Missing interval represented as numeric zero — HIGH / FIXED.** Gap/invalid/boundary intervals now have no accepted delta; only a valid interval may legitimately have numeric `0 kWh`.
6. **Energy identity/hardware replacement — HIGH / FIXED.** Energy identity represents commissioned electrical-service continuity. Source/asset replacement does not silently reset or inherit lifetime; continuity transfer is explicit.
7. **Generic parent lifetime/topology move — HIGH / FIXED.** Parent period Energy uses temporally attributed deltas; arbitrary parent lifetime is not the sum of today's child lifetimes. QDF circuit-00 remains a narrow wire-compatibility contract.
8. **Timescale refresh holes — HIGH / FIXED.** Refresh safety is exact-range based. A rolling refresh frontier cannot cross non-contiguous dropped RAW holes.
9. **Archive VERIFIED vs COMMITTED — MEDIUM / FIXED.** REQUIRED archive is satisfied only after verification plus durable final manifest/catalog commit.
10. **Permanent-history sizing horizon — MEDIUM / FIXED.** P10 horizon is a sizing/procurement horizon, never an implicit deletion date.

The P9/B-17 workbook gate is now **resolved**: the approved `Modbus_TCP_v1.3.xlsx` was inspected directly and confirms FLOAT32/two-register/high-word-first semantics for the v1.3 interface, including the three status points.

One intentionally unresolved deployment gate remains and MUST NOT be guessed:

- **P10/E-16/K-***: FIELD measurements for production cadence/jitter, bytes/day, WAL/reserves and final **Guardian** LOW/HIGH/EMERGENCY thresholds. This does **not** block asking the client for the already-approved 4 vCPU / 16 GB / 200 GB expandable VM baseline.

This is an explicit activation gate rather than an internal architectural contradiction. After the corrections above, no known P0-P11 rule authorizes silent Energy reset, double integration, lost acknowledged MQTT projection, CANONICAL RAW retirement without replacement, or unreviewed Modbus wire drift.

## 15B. Closure Review — 2026-12-02

**Verdict:** **PASS — APPROVED FOR BUILD (user approval 2026-12-02)**

The closure review checked whether P0-P11 still contains any unresolved **design decision** that would force an implementer to invent semantics during BUILD.

### Closure criteria

| Criterion | Result | Closure evidence |
| --- | --- | --- |
| P0 electrical semantics | PASS | V/I authority, derived P, interval Energy, lifetime/window semantics and hierarchy rules are frozen |
| P1 lifetime ownership/state machine | PASS | continuity identity, baseline state, cadence/gap profile, duplicate/out-of-order/gap/calibration/source/restart rules are explicit |
| P2 Current State | PASS | durable per-metric state, restart hydration, freshness and P1 Energy dependency are explicit |
| P3 permanent history | PASS | HOURLY/DAILY/MONTHLY composition, Energy deltas, provenance, topology and freeze semantics are explicit |
| P4 historical queries | PASS | requested range, source tier, effective resolution, Energy semantics, coverage and errors are explicit |
| P5 migration/backfill | PASS | T0, baseline-pending bridge, identity resolution, idempotent backfill, reconciliation and cutover states are explicit |
| P6 Storage Guardian | PASS | eligibility, pressure states, fail-closed rules, chunk retirement, emergency behavior and audit are explicit |
| P7 COLD archive | PASS | canonical/source-capture archive classes, Parquet/ZSTD, COMMITTED gate, checksum/readback and restore isolation are explicit |
| P8 Timescale lifecycle | PASS | lifecycle states, refresh exclusion, freeze barrier, revision and version pinning rules are explicit |
| P9 Modbus/Metasys | PASS | approved `Modbus_TCP_v1.3.xlsx` is the external authority; FC04/FLOAT32/addresses/units/Unit IDs are frozen |
| P10 capacity model | PASS FOR DESIGN | client baseline is 4 vCPU / 16 GB / 200 GB expandable with 500 GB / 1 TB tiers; FIELD-derived Guardian thresholds intentionally remain runtime certification data |
| P11 acceptance gates | PASS | blocker classes, evidence bundle, failure injection, Golden Path and ACTIVE authorization are explicit |

### Repository drift review

At closure time the planning branch remains **7 commits behind current `main`** because CAL-01 UI work landed after the planning branch diverged. The planning diff against current `main` is limited to documentation: the hardening plan, the Modbus output contract correction, and the client delivery runbook correction.

The seven newer `main` commits modify only CAL-01 UI documentation/components/messages/tests:

- visible zero-adjustment state;
- breaker-detail calibration presentation;
- related translations/tests.

They do not change the canonical calibration authority, persistence semantics, telemetry-store schema, Modbus wire contract, storage lifecycle or P0-P11 architecture.

The current CAL-01 UI contract remains compatible with this plan:

- effective current remains operational current;
- raw/original current remains auditable;
- factor/version remains an internal audit mechanism;
- a 0.00% adjustment does not synthesize a calibration version;
- P1 still treats an actual calibration-version boundary as an Energy continuity boundary.

Therefore the branch divergence is a **merge hygiene condition**, not a design blocker. Before merge, GitHub must show the plan changes merge cleanly against the then-current `main`; no implementation work is authorized merely by synchronizing the branch.

### Documentation consistency closure

The approved customer workbook directly confirms:

- Modbus TCP;
- port 502;
- Read Only;
- FC04;
- 0-based / 4xxxx references;
- IEEE-754 FLOAT32;
- two registers per point;
- ABCD/high-word-first;
- QDF-2/4/5 Unit IDs 1/2/3;
- V/A/kW/kWh;
- extension status points at 1072/1075/1078 as FLOAT32/no-units.

The stale delivery-runbook wording that previously described FC03/FC04 and W/kW as an unresolved gate is corrected on this planning branch.

The approved client appliance baseline is also consistent with P10:

`4 vCPU / 16 GB RAM / 200 GB SSD expandable -> 500 GB -> 1 TB`.

### Intentionally deferred values are not open architecture

The following remain unknown until BUILD/FIELD/UAT and therefore do **not** block plan closure:

- exact production cadence/jitter distribution;
- certified `max_integration_gap_seconds`;
- measured RAW/Mongo/rollup bytes/day;
- WAL/temp/maintenance reserves;
- final Guardian LOW/HIGH/EMERGENCY thresholds;
- contractual guaranteed RAW days after FIELD measurement;
- measured compression/archive ratios;
- P11 PASS/FAIL evidence from the implemented system.

The design already defines how each value is measured, validated and what behavior is permitted before it exists. Until those measurements/certifications pass, Guardian remains OBSERVE/DRY_RUN.

### Closure result

No known unresolved internal architecture decision remains in P0-P11.

The plan is therefore:

`APPROVED FOR BUILD -> merge PLAN docs -> create implementation branch -> BUILD/TEST/UAT`

User approval was granted on 2026-12-02. This approval authorizes merging the approved PLAN/documentation to `main` and creating the implementation branch; it does **not** by itself enable retention or authorize unreviewed runtime/Modbus behavior outside the frozen contracts.

## 16. Delivery sequence

Implementation must follow this order:

1. freeze semantic contracts and source cadence/authority profiles;
2. add durable SOURCE CAPTURE -> canonical projection outbox/cursor where cross-store delivery applies;
3. add canonical lifetime/delta model including baseline-pending migration state;
4. separate durable Current State;
5. add hourly/daily/monthly rollups;
6. add Historical Query Router;
7. run non-destructive backfill and T0 baseline reconciliation;
8. reconcile old/new history and drain canonical projection backlog;
9. add Storage Guardian in OBSERVE mode;
10. add archive/manifest verification including SOURCE CAPTURE policy where required;
11. run Guardian DRY_RUN under simulated pressure;
12. validate Modbus/Metasys and all UI hierarchy consumers;
13. only then enable destructive ACTIVE mode.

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
2. An acknowledged profiled MQTT capture cannot disappear between SOURCE CAPTURE and canonical P1/P2 projection; pending work is durable and replayable.
3. CANONICAL RAW may be sacrificed only after replacement gates pass; CURRENT, LIFETIME and permanent rollups may not be sacrificed by P6.
4. SOURCE CAPTURE has a distinct retention/archive contract; Timescale Guardian does not pretend to govern Mongo TTL.
5. Storage pressure must never make the operating system/PostgreSQL run out of working space by design.
6. Historical resolution may decrease; historical electrical knowledge must remain queryable.
7. Missing/unaccepted interval data is not numeric zero.
8. Current topology does not rewrite historical topology.
9. Generic parent lifetime is not the sum of today's child lifetimes when membership can change.
10. Modbus/Metasys never becomes the canonical persistence source.
11. No Guardian-managed CANONICAL RAW is destroyed until another verified permanent representation of that period exists.
12. REQUIRED archive is satisfied only by COMMITTED catalog state after object readback verification.
13. FROZEN/RAW_DROPPED ranges are excluded from later destructive refresh.
14. Production Energy integration gap must be certified against actual source cadence/jitter.
15. P6 ACTIVE remains fail-closed whenever projection, lifecycle, archive, capacity or wire-compatibility evidence is uncertain.
