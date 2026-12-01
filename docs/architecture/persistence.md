# Persistence Architecture

## Production

```text
Application use case
    ↓
TopologyRepository
    ↓
MongoTopologyRepository
    ↓
MongoDB
    ↓
topology_nodes
```

## Canonical topology document

Every topology document contains:

- `id`;
- `kind`;
- `parentId`;
- `name`;
- `lifecycle`;
- `createdAt`;
- `updatedAt`;
- optional `legacyId`;
- kind-specific domain state.

Device and Equipment are sibling documents with the same parent Container/Rack ID.

## Aggregate atomicity

CAS remains inside Container/Rack persistence so a rack occupancy update can be committed as part of one aggregate mutation.

BDFB internal structure remains inside Device persistence.

PowerPath is a separate aggregate.

## Index baseline

`topology_nodes`:

- unique `id`;
- parent/lifecycle/name;
- kind/lifecycle;
- sparse serial lookup.

`power_paths`:

- unique `id`;
- source reference;
- target reference.

## Runtime modes

- `APP_PERSISTENCE=mongodb` — production persistence.
- `APP_PERSISTENCE=memory` — test/development adapter only.

Production rejects memory mode.


## CAL-01 calibration persistence

A Circuit Breaker Equipment may contain optional `currentCalibration.versions[]` as canonical technical configuration. This is stored with the Equipment topology document so calibration changes use the same atomic Equipment persistence boundary.

Each version contains `version`, `factor`, `validFrom`, optional `validTo` and `status`. Only one version may be ACTIVE.

TimescaleDB stores measurement-time provenance separately:

- `current_a` — effective/operational current;
- `raw_current_a` — source current before calibration;
- `current_calibration_factor`;
- `current_calibration_version`.

The schema addition is migration `006-current-calibration.sql`. Changing the current Equipment calibration never rewrites previous Timescale rows.
