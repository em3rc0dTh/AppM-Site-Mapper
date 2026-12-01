# Testing and Certification Strategy

Testing follows architecture and domain invariants rather than relying on UI snapshots.

## Layers

1. **Unit tests** — pure domain behavior such as geometry, CAS, BDFB validation and telemetry normalization.
2. **Integration tests** — application services, repositories/adapters, RBAC and module interactions.
3. **System certification** — one cross-module golden path across the reconstructed product.
4. **Production build** — verifies deployable Next.js compilation.
5. **Dependency audit** — rejects high-severity production dependency advisories.

## CI sequence

```text
install
→ typecheck
→ lint
→ format
→ unit
→ integration
→ system certification
→ build
→ production dependency audit
```

## Golden path

G14 certifies:

```text
Identity/Auth
→ Topology
→ deep links
→ Blueprint
→ CAS
→ Rack Elevation
→ Device/Equipment
→ BDFB
→ PowerPath
→ Telemetry
→ Workspace
→ RBAC negative path
→ logout/session invalidation
```

See `docs/testing/system-certification.md`.

## Documentation integrity

The primary README and MVP documentation entrypoints are checked for missing
relative links by `npm run docs:check` and the CI job. A passing link check
proves navigation paths exist, **not** that textual claims represent a live
production deployment. Verify demo evidence separately using the
[MVP readiness matrix](../release/MVP-READINESS.md).

## Truth boundary

Repository CI does not prove production MongoDB/MQTT connectivity, customer-data migration execution, physical hardware integration or production-scale load. Those require operational evidence.


## CAL-01 certification coverage

Current calibration adds mandatory tests at each relevant layer:

- **Unit:** single ACTIVE calibration, factor application and no double-calibration.
- **Integration:** `CAL-001 → CAL-002` version transition through Equipment configuration.
- **Telemetry integration:** RAW current is preserved; effective current is produced before derived power/energy.
- **UI contract:** Panel columns remain unchanged; calibration detail appears only on Circuit Breaker detail/configuration.
- **History contract:** Timescale serialization carries effective current plus RAW current, factor and version.
- **CI/build:** typecheck, lint, format, unit/integration tests and production build remain release gates.

Repository CI proves software behavior only. It does not certify the physical accuracy of a Hall sensor or a field-derived factor.
