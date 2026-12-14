# SiteMapper Notification Connectors V1 — Implementation Summary

**Status:** implemented in the general SiteMapper release line.  
**Canonical review/documentation branch:** feat/notification-connectors-v1  
**Implementation merge commit:** b4249e35d950033b9900fb7799bfd6d3d67ff0b2  
**Scope:** general SiteMapper line.  
**Telxius:** outside the closed Telxius baseline and UAT v1.3.

The complete documentation package is [docs/notification-connectors-v1/README.md](../notification-connectors-v1/README.md).

## Runtime boundary

Alarm transitions are canonical first. Notification delivery is attached through an infrastructure decorator around the alarm repository. The transition is persisted before notification delivery is enqueued.

A connector/configuration failure cannot roll back the canonical alarm transition.

## Implemented software paths

- Air-gapped local: Alarm Center plus explicit-opt-in browser desktop notification for new unacknowledged WARNING/CRITICAL alarms.
- Customer infrastructure: Webhook LAN, SNMPv2c Trap, Syslog, SMTP LAN.
- WAN Relay: SiteMapper-side HTTPS RELAY connector with Bearer or HMAC authentication.
- Out-of-band GSM / Data Diode: not implemented in V1.

## Durable outbox

MongoDB deployments use notification_deliveries.

Each alarm transition creates an independent delivery per routed connector.

States:

```text
PENDING
DISPATCHING
RETRYING
DELIVERED
FAILED
```

Worker claims use expiring leases. A process interruption during DISPATCHING can be recovered after lease expiry. Delivery is therefore at-least-once and receivers should deduplicate with stable delivery/event identifiers.

## Configuration

External connector delivery is disabled by default.

```text
NOTIFICATIONS_ENABLED=false
```

Connector definitions use NOTIFICATION_CONNECTORS_JSON and severity routes use NOTIFICATION_ROUTES_JSON. Secret values remain in separately named environment variables.

See [Deployment and Configuration](../notification-connectors-v1/deployment-and-configuration.md).

## Security

- RELAY requires HTTPS and authentication.
- Production plaintext transports require explicit acknowledgement flags.
- The notification subsystem exposes no command ingress.
- Diagnostics require alarms:read.
- Secret values are not returned by diagnostics.
- External delivery failure is isolated from alarm state.

See [Security Architecture and Assurance](../notification-connectors-v1/security-architecture-and-assurance.md).

## Commissioning status

The adapters are implemented, but each real customer destination still requires endpoint-specific commissioning and UAT. Repository CI does not prove that a customer's NMS, SIEM, SMTP server or Relay is correctly configured.

See:

- [Commissioning and Validation](../notification-connectors-v1/commissioning-and-validation.md)
- [UAT Addendum](../notification-connectors-v1/uat-acceptance.md)
- [As-Built and Scope](../notification-connectors-v1/as-built-and-scope.md)
