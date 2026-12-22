# BDFB general overview operation recovery

## Scope

Restore the previously implemented BDFB operational inspector on the general
BDFB Device view only. Physical is the default. Operation requires server-side
`telemetry:read` permission. A panel- or breaker-focused deep link remains
physical-only. No Maintenance tab is restored.

The existing inspector provides overview, SNMP feed/MIB, controller history,
alarms and traps. It receives the full BDFB descendant scope and existing
commissioned bindings. No collector, Modbus, MQTT, database, credential or
commissioning implementation changes are included. Administrative commissioning
relocation is not part of this hotfix.

## Acceptance

- General BDFB view: Physical and Operation only; health status remains visible.
- Panel and breaker focus: no BDFB Operation switcher.
- Existing rack, room and equipment views unchanged.
- All supported roles with telemetry read permission can inspect operation.
- On an isolated test instance, verify all five operational tabs against the
  commissioned source and confirm that SNMP history and traps are scoped to the
  correct BDFB.
- No deployment or promotion to a running field environment.

Unit regression coverage is provided in
`tests/unit/bdfb-overview-operation.test.tsx`. CI and browser acceptance must
pass before merge; this note makes no claim of live field validation.
