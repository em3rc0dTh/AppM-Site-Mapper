# Telemetry Contract

**Gate:** G10 extension  
**Status:** Accepted — independent Equipment identity and BFDB point projections (2026-10-12)

## Product boundary

AppM Site Mapper is the visual and ordered application surface for telemetry obtained through the configured MQTT data provider.

The data provider is replaceable. Today it may be the BFDB emulator/broker environment; later the broker URL, credentials or provider infrastructure may change without moving emulator logic into this repository.

AppM does **not** clone or own:

- the BFDB field emulator;
- the external BFDB Telemetry Gateway Modbus server (Site Mapper now owns its own independent Modbus TCP output sidecar);
- the broker lifecycle;
- Metasys commissioning logic.

AppM consumes MQTT and exports only **accepted, explicitly commissioned** breaker measurements through its own isolated Modbus TCP service. That service is not a dependency of historical TimescaleDB writes. See [Modbus TCP output](./modbus-tcp-output.md).

## Flow

```text
BFDB emulator / future provider
→ MQTT broker
→ AppM server-side native MQTT adapter
→ topic + payload validation
→ source identity resolution
→ BFDB breaker binding
├→ accepted electrical patch → Site Mapper history writer → TimescaleDB
└→ in-process Latest State → authenticated SSE → AppM interface
```

The browser never receives MQTT credentials and never connects directly to the broker.

TimescaleDB is part of the Site Mapper persistence boundary. It is not owned by the emulator or BFDB gateway repository. The field source may disappear or be replaced without changing Site Mapper historical ownership.

## BFDB wire envelope

The BFDB profile accepts the gateway/emulator envelope:

```text
topic: data/dev/<serial>
```

```json
{
  "msgid": "2289",
  "method": "update",
  "sn": "EMU-BFDB-01",
  "timestamp": 1790580000,
  "sendtime": 1790580001,
  "version": 1,
  "reported": {
    "0_1_1": {
      "state": "ONLINE",
      "U1": "13.82",
      "I1": "3.46",
      "P1": "47.83",
      "EP1": "0.5074"
    }
  }
}
```

Rules:

- `method` must be `update`;
- topic serial and payload `sn` must match;
- malformed timestamps are rejected;
- source observed time, source send time and AppM receive time remain distinct;
- raw payload state, including P/EP fields, remains inspectable;
- V/I are normalized from the commissioned source point when present;
- BFDB operational P/E are derived by Site Mapper from accepted V/I; raw P/EP remain audit evidence only.

### BFDB operational power and energy contract

For BFDB/QDF operational telemetry, Site Mapper treats the commissioned voltage and current
channel as the electrical source authority. Device/gateway `P1/P2` and `EP1/EP2` remain
inside the preserved raw MQTT envelope but do not govern LIVE state, alarms, history or
Modbus.

```text
U1/U2 -> voltageV (SOURCE)
I1/I2 -> currentA (SOURCE)

powerW = voltageV * currentA
energyKwh = integral(powerW, real accepted intervals)
```

Power is derived only from V and I belonging to the same observed frame. Current sign is
preserved. Energy uses trapezoidal integration between accepted samples and does not
interpolate gaps larger than the configured limit (120 seconds by default). On restart, the
accumulator may resume only from historian state explicitly tagged as Site Mapper-derived;
raw/source EP is never adopted as the derived baseline.

Canonical breaker power remains W internally. Contractual/operator presentation remains kW:

```text
kW = powerW / 1000
```

See [BFDB derived electrical contract](./bfdb-derived-electrical-contract.md) and
[BFDB power unit compatibility note](./bfdb-power-unit-contract.md).

## MongoDB remains the ordered application structure

Existing MongoDB topology remains authoritative for AppM structure:

```text
Device(BDFB)
└── Shelf
    └── Frame
        └── Panel
            └── Breaker / Holder
```

MQTT does not create or rename that hierarchy.

The source identity resolves to an ACTIVE Device/Equipment either by:

1. matching MQTT serial to the stored `serialNumber`; or
2. `MQTT_SOURCE_DEVICE_MAP`, mapping an external source serial to an AppM Device ID.

Example:

```text
MQTT_SOURCE_DEVICE_MAP={"EMU-BFDB-01":"<device-id>"}
```

This is useful when local MongoDB contains a stable customer/device identity while the emulator uses `EMU-BFDB-01`.

## Breaker binding

MQTT raw point identity is a binding, not the breaker primary identity.

A breaker `TelemetryBinding.targetId` means **the measurement is attributed to that breaker**.
It does not mean that the breaker itself produced the MQTT packet. Measurement origin and
observed asset are deliberately separate:

```text
measurement source → raw point → TelemetryBinding → observed Equipment
```

Current supported provenance patterns include:

- `PANEL_POSITION`: the parent Panel is the measurement source; its canonical
  `serialNumber` is the source identity, its `telemetryPointPrefix` defines the point group,
  and the breaker's physical slot resolves the candidate raw point.
- `ACREL_METER_CHANNEL`: an existing Acrel meter Equipment measures a channel, an existing
  gateway Equipment transports/publishes it, and an explicit binding attributes the point to
  the existing breaker.
- independent Equipment SOURCE: the observed Equipment is also the authenticated source.

No `MeteringDevice`, channel, or sensor entity is introduced merely to represent provenance.
Create a physical Equipment only when Site Mapper needs to inventory/manage that hardware
independently.


Only explicit, active `TelemetryBinding` records are authoritative: source identity, raw point ID, target Equipment ID and metric. A binding may be created by an operator-controlled commissioning flow or by the automatic reconciliation rule below; telemetry is never attributed to a breaker until that durable binding exists.

## Automatic BFDB binding reconciliation

MQTT is observation input, not physical-inventory authority. Site Mapper **never creates a Device, Panel or Circuit Breaker from MQTT traffic**.

For the current BFDB v1 profile, an unbound raw point may be promoted to an explicit `TelemetryBinding` only when all of these conditions are true:

1. the MQTT serial has already resolved uniquely to one active BDFB inventory identity;
2. the raw point matches the supported `0_<group>_<position>` grammar;
3. the BFDB profile maps that group deterministically to one panel label (`1=A3`, `2=A2`, `3=B3`, `4=B2`);
4. exactly one active panel with that label exists under the resolved BDFB;
5. the referenced position is already occupied by an active `CIRCUIT_BREAKER` in Site Mapper;
6. the breaker belongs to that panel and BDFB through a valid active topology chain;
7. the metric is actually present and numeric in the MQTT packet; and
8. no active binding already assigns that source point/metric or the target breaker/metric to a conflicting source.

When those conditions are met, Site Mapper persists an idempotent `AUTO_RECONCILED` point binding and can present the measurement immediately. Replaying the same packet does not create duplicates.

If the breaker does not yet exist, the point remains RAW/unmapped. When an operator later creates the breaker in the matching Site Mapper panel/position, a subsequent MQTT packet can reconcile automatically.

Automatic source binding is intentionally limited to the authoritative metrics:

```text
I1 only         -> CURRENT binding only
U1 only         -> VOLTAGE binding only
U1 + I1         -> VOLTAGE + CURRENT bindings
P1 / EP1        -> preserved RAW only; no automatic POWER/ENERGY source binding
```

Once same-frame V and I are available on a commissioned circuit, Site Mapper derives canonical
POWER and ENERGY operational metrics. Missing V or I is not inferred and is never converted to
zero. An explicit numeric zero remains a real measurement.

A malformed, ambiguous or conflicting point remains unmapped. Automatic reconciliation never retargets a pre-existing binding and never overwrites operator/field commissioning.

Physical panel order by itself, a free-form `rawPointId` attribute or `BFDB_TELEMETRY_BINDING_MODE=panel-order-24` still do not certify a mapping outside this governed BFDB profile. Unmapped points remain visible as unmapped; they never become invented breaker readings.

## Latest State and partial MQTT updates

The BFDB source may rotate batches and may send partial point updates.

AppM merges Latest State by breaker and metric.

Therefore:

```text
missing field != zero
missing field = not updated
explicit "0.00" = real zero
```

A state-only patch does not erase the last accepted canonical V/I/P/E values and does not create a new derived electrical sample.

Each normalized electrical metric retains the source observation time from the MQTT envelope.

The raw `reported` object is also merged per point so rotating 24-point batches accumulate into the current source state instead of replacing previous panels.


## Historical telemetry persistence

Historical electrical telemetry is durable Site Mapper data.

The accepted normalized MQTT patch is persisted before Latest State carry-forward can alter its meaning.

Therefore:

```text
accepted MQTT patch
├→ TimescaleDB historical sample
└→ Latest State merge
```

For BFDB, history receives the canonical accepted electrical patch: source V/I plus any P/E
derived from same-frame V/I before persistence. Raw P/EP are not promoted into canonical history.

A state-only patch does not create a new derived electrical history row. Missing V or I never
causes Site Mapper to invent a new P/E sample or to copy a stale value into a new historical
observation.

The canonical local table is `telemetry_samples`, keyed operationally by source identity, AppM device/breaker identity, raw point identity and observation time.

Historical UI/query windows are:

```text
24h
7d
15d
1M
```

Panel history includes only BREAKER bindings that belong to that panel. Whole-BDFB history includes all configured BREAKER bindings. HOLDER endpoints are excluded.

The query path is owned by Site Mapper:

```text
AppM history API
→ Site Mapper telemetry-store adapter
→ Site Mapper TimescaleDB
```

It does not query a gateway/emulator-owned database.

## Browser realtime transport

`GET /api/telemetry/stream`:

- requires `telemetry:read`;
- emits an initial Latest State snapshot;
- emits merged `telemetry` SSE events;
- sends heartbeat comments every 15 seconds;
- rejects additional streams above `TELEMETRY_MAX_STREAMS`.

The BDFB chassis consumes this authenticated stream and presents MQTT values on the already-existing breakers.

## MQTT transport

The native server adapter supports `mqtt://` and `mqtts://` using Node TCP/TLS.

It performs CONNECT, SUBSCRIBE, PING and PUBLISH parsing, acknowledges QoS 1 messages and reconnects with bounded exponential backoff.

Changing providers should normally require changing runtime configuration:

```text
MQTT_BROKER_URL
MQTT_USERNAME
MQTT_PASSWORD
MQTT_TOPIC_PREFIX
MQTT_TOPIC_FILTER
```

rather than changing the BDFB UI or copying provider code into AppM.

## Secrets

Broker URL and credentials exist only as runtime environment values.

Never expose them to browser code or commit them.

## Development ingestion

`POST /api/telemetry/ingest` exists only outside production and requires `settings:write`.

It exercises the same normalization, source mapping, BFDB binding and Latest State path as a real MQTT message.

## Current truth boundary

This integration certifies the AppM MQTT-consumer path and breaker presentation contract.

It does not claim:

- real AMC/AWT physical identity has been commissioned;
- a production MQTT endpoint has been approved;
- Metasys has been commissioned;
- AppM reuses or implements the external `bfdb-telemetry-gateway` Modbus server (it operates a **separate, Site Mapper-owned** Modbus TCP output sidecar instead);
- the field emulator is a production dependency;
- the BFDB gateway owns Site Mapper historical telemetry.


## Independent Equipment telemetry — current rule

[ADR-017](../adr/ADR-017-independent-equipment-telemetry.md) is authoritative for independent identities, source authentication, transition and aggregation. Every active Equipment can own a source, including a nested module or breaker. Matching a unique SN binds to that exact Equipment, not its owning Device. Own measurements and explicit gateway point measurements are available through the reusable inspector.

`GET /api/telemetry/entity` provides authenticated exact-target LIVE/history. `telemetry_entity_samples` stores generic patches with original target and source identity; existing `telemetry_samples` remains the BDFB electrical projection. History does not infer attribution from the current serial number. BDFB aggregates explicitly select canonical breaker readings across source Equipment while retaining per-reading provenance.


## Telemetry on every breaker bar (2026-10-12)

In the BDFB chassis, opening a panel renders a separate LIVE status and four values
(V, A, kW and kWh) **inside each existing Circuit Breaker bar**. Selecting the
breaker opens its per-breaker inspector with the same exact source identity,
raw point (when applicable), timestamp and available metrics. The whole-BDFB
average remains a separate aggregate and never replaces an individual reading.

The display accepts exactly two proven attribution paths:

1. **Explicit BFDB gateway binding:** a canonical Breaker Equipment ID has
   active source identity + raw point + metric bindings. The BDFB projection
   attaches the resulting measurement to that breaker only.
2. **Independent Equipment SOURCE:** the breaker itself owns a verified
   Equipment target binding (for example through its unique serial number)
   and reports canonical scalar fields `voltageV`, `currentA`, `powerW`,
   `energyKwh`. Reported units must agree with V/A/W/kWh.

A raw panel payload such as `0_1_1`, `0_1_2` **does not** prove which
physical breaker owns each point. There is no automatic panel-order
assignment and no copying of the panel payload to its children.
Explicit commissioning/bindings remain required if the publisher reports
the whole panel and its individual breakers do not have their own source.

For the real Acrel dual-channel field layout, a commissioned raw identity such
as `0_1_1` is a compatibility alias for **channel 1 only**. The canonical
channel-qualified identities remain `0_1_1#1` for channel 1 and `0_1_1#2`
for channel 2. A raw alias can never supply U2/I2/P2/EP2. Automatic
reconciliation must not create a duplicate `#1` binding when the raw channel-1
alias already exists. LIVE projection, durable history and Modbus FC04 consume
the same resolved binding semantics.

The field BFDB/Acrel publisher cadence is nominally 5 minutes. Transport receipt
time is the connectivity authority: values remain `LIVE` through 6 minutes
(5 minutes plus 20% jitter allowance), become `STALE` after 6 minutes, and
become `OFFLINE` only after 15 minutes (three missed nominal intervals).
Embedded source timestamps are compared with `receivedAt`; a divergence greater
than 30 seconds is surfaced as `CLOCK SKEW` instead of falsely declaring the
transport offline. The last accepted values remain inspectable through the
STALE window.

An explicitly mapped breaker without a usable accepted measurement shows
`MAPPED · NO LIVE READING`. An unbound breaker shows
`UNMAPPED · NO BREAKER BINDING` and four placeholders.
An empty Holder position is not treated as a breaker and never shows readings.
Source serial, raw point and last packet time remain visible on the bar.

This UI change does not create missing persisted bindings, import a new
source or certify the physical correspondence of points in the field.


## Equipment Composition breaker readouts (2026-10-12)

The canonical Equipment page at `/device/<panel-equipment-id>` now uses the
same authenticated Latest State transport as the BDFB chassis. Every installed
CIRCUIT_BREAKER occupying a positional slot displays a compact readout with
Voltage (V), Current (A), Power (kW), Energy (kWh), data freshness, MQTT publisher
identity, raw point where applicable, and receive timestamp. A free/empty
position remains a pure capacity slot, with no invented metrics.

This is deliberately **not** an automatic 24P point allocator. The parent Panel
having serial `EMU-BFDB-03` only authenticates/resolves the Panel source.
To show `0_1_1` on its existing child Circuit Breaker, create explicit ACTIVE
MQTT TelemetryBindings for that breaker Equipment ID, source serial, raw point
ID and each supported electrical metric. Alternatively the breaker itself can
publish canonical scalar telemetry from an independently bound SOURCE SN.
The server supplies active breaker bindings to the client only for users with
`telemetry:read`, and the UI rejects raw parent readings as attribution
evidence.

With an explicit binding but no usable sample, the bar says `NO DATA`.
Without a binding, it says `UNMAPPED`. For the 5-minute BFDB/Acrel cadence,
received packets are `LIVE` through 6 minutes, `STALE` from 6 to 15 minutes,
and `OFFLINE` after 15 minutes. A fresh MQTT packet whose embedded source clock
differs from its receive time by more than 30 seconds is `CLOCK SKEW`: its
verified measurements remain visible and count as reporting, while the clock
fault remains explicit. Incompatible metric units are ignored, and multiple
competing sources produce `CONFLICT`.
Historical data, Device power paths and Mongo Equipment topology are
unchanged. No data migration is required.

## Incident: Panel LIVE but child Circuit Breaker NO DATA (2026-10-13)

Observed in Equipment Composition: the panel Equipment publishes MQTT source
`EMU-BFDB-03` with raw `0_1_1` values (U1/I1/P1/EP1), while its occupied
Circuit Breaker slot shows `MQTT · NO DATA`.

The original fanout assumed that a BDFB power-path presentation exists and
includes that breaker. Its `breakerView` requires an active `POWER OUTPUT`
AccessPort. Thus a physical inventory breaker could have a verified telemetry
point mapping but still fail to receive its own projected sample before its
electrical wiring was commissioned. Recognizing the parent SN does not
authenticate an individual circuit-to-breaker relationship.

The accepted BFDB ingest path now **also** derives a canonical individual
Equipment patch for an ACTIVE, physically valid CIRCUIT_BREAKER with an
explicit and unambiguous `TelemetryBinding` tuple:
`MQTT / sourceIdentity / sourcePointId / EQUIPMENT / breakerId / metric`.
The Equipment must belong to the source's owning Device; its ancestor chain
must remain valid. The parent still retains its original raw payload;
the child patch contains only its bound scalar metrics and its own target ID.
This path does not require an AccessPort or a BDFB electrical-path projection.
Competing targets, duplicate metric claims and breakers owning an independent
SOURCE binding are excluded. Existing history writes retain their original
source, target, raw point, and timestamps. No automatic positional inference
has been introduced.

For the observed values, when the physical relationship is **verified** and
the four bindings target the actual installed breaker ID, the child patch
contains canonical internal `voltageV=13.78 V`, `currentA=1.93 A`,
`powerW=26.64 W` and `energyKwh=0.2795 kWh`. The operator-facing Power presentation is
`0.02664 kW`. Values are an observed example, not defaults.

If the breaker still shows NO DATA after updating, the bar displays the
expected source/point (or independent SN). A missing, stale, wrong-target or
wrong-source binding must be corrected at the inventory/telemetry binding
level; a panel SN alone never assigns `0_1_1` to position 01.
To diagnose using the authenticated application, inspect:
`GET /api/telemetry/entity?targetId=<breakerEquipmentId>&window=LIVE`,
and `GET /api/telemetry/diagnostics`. Verify the source's accepted packets
and the broker ACL separately.

This change is additive. No topology changes, schema migrations, fabricated
power paths or implicit binding reassignments are performed.

## Equipment MQTT point prefix commissioning

For an Equipment with `childMode=POSITIONAL`, the operator may declare
`telemetryPointPrefix` when the Equipment is created or later through
**Configure Equipment**. Example: `0_2` on a 24-position Panel describes
candidate external point labels `0_2_1` ... `0_2_24`. A 22-slot or 48-slot
Equipment may use its own independent prefix. Prefix is not derived from
the Equipment's position among siblings and is never forced to `0_1`.

- `telemetryPointPrefix` is optional; existing Equipment remain valid.
- The field is stored on the canonical Equipment in MongoDB and returned by
  existing Topology GET endpoints. It is not a Warehouse template default.
- Create routes, root/child Warehouse instantiation, and authenticated
  `PATCH /api/topology/<equipment-id>` (`action=configure-equipment`) use
  the same validation. Blank input clears the prefix. For a non-empty prefix,
  `childMode=POSITIONAL` is mandatory.
- Allowed prefix syntax: 1-80 ASCII letters/digits joined by underscores.
  Topic wildcards, paths, whitespace and raw JSON are rejected.
- Changing prefix never rewrites existing breaker TelemetryBindings or migrates
  source/historical data. The UI clearly identifies the prefix as an **address
  declaration**, not a certified source/Breaker identity.
- To display individual breaker values, commission the exact source SN,
  `sourcePointId`, metric and breaker Equipment target with verified bindings.
  The operator-defined prefix provides the candidate raw-point group but does
  not authorize silently inferring the physical wiring.
- Panel slot count does not establish that every numbered point actually
  exists in the source payload. Source/group range must be verified independently.

No data migration is required to add this optional field to existing Equipment.

## DC BDFB Configuration 4 amendment (2026-10-21)

This MQTT/Modbus breaker contract is unchanged. An independently commissioned
Eltek/Delta SNMP **input** shunt is a separate measurement target and must
never be summed with or substituted for per-breaker MQTT points. For a BDCBB
Configuration 4 BDFB, four physically confirmed input identities A1/A2/B1/B2
are required for a certified whole-cabinet SNMP load. The canonical extension
is appended to [Domain Contract v1.2](../domain/contracts/v1.2/domain-contract.md)
and the executable commissioning rules are appended to
[SNMP input-feed telemetry](snmp-feed-ingestion.md).


## CAL-01 current measurement calibration

A commissioned Circuit Breaker may carry one ACTIVE versioned current adjustment. The source MQTT envelope is not mutated.

```text
I source -> rawCurrentA
rawCurrentA * active factor -> currentA
abs(voltageV * currentA) -> powerW
integral(powerW) -> Site Mapper energyKwh
```

The effective `currentA` is the value used by Latest State, operational views, aggregates, alarms, history and the accepted Modbus output path. The same metric retains `rawValue`, `calibrationFactor` and `calibrationVersion` as provenance.

Timescale `telemetry_samples` stores `current_a` as the effective value and additionally stores `raw_current_a`, `current_calibration_factor` and `current_calibration_version`. The original MQTT packet remains separate RAW evidence.

Calibration is per canonical breaker Equipment. Factors from one QDF are never copied to another QDF as an implicit default. Absence of an approved calibration is equivalent to factor 1.0000.

See [Measurement Calibration Layer](../architecture/measurement-calibration.md) and [Calibration UI](../ui/measurement-calibration-ui.md).
