# SiteMapper Alarm Extra — Notification Connectors V1

**Status:** software implemented; documentation package complete; customer-specific connector commissioning pending.  
**Canonical review branch:** feat/notification-connectors-v1  
**Source baseline:** release/full-current-20261211 at b4249e35d950033b9900fb7799bfd6d3d67ff0b2  
**Telxius:** explicitly outside the closed Telxius baseline and outside UAT v1.3.

This folder is the entry point for the SiteMapper Alarm Notification Extra. It distinguishes what is implemented in SiteMapper from what still depends on a customer's NMS, SIEM, SMTP server, relay, firewall, OID allocation, or out-of-band hardware.

The governing product principle is simple:

> Alarm generation, persistence, acknowledgement and clear are local SiteMapper responsibilities. External delivery is optional and must never become a prerequisite for the Alarm Engine.

## What V1 implements

- Local Alarm Center remains the canonical alarm surface.
- Browser desktop notifications for newly observed WARNING and CRITICAL active alarms, after explicit browser permission.
- Durable MongoDB notification outbox with independent delivery records per connector.
- Severity-based routing.
- Event filtering per connector.
- Retry with bounded attempts.
- Expiring worker leases and recovery after process interruption.
- Webhook LAN delivery.
- HTTPS Relay delivery using Bearer or HMAC authentication.
- RFC 5424-style Syslog over UDP, TCP or TLS.
- SMTP over plaintext LAN, STARTTLS or implicit TLS, with optional AUTH PLAIN.
- SNMPv2c Trap output with customer-supplied community and OIDs.
- Authenticated diagnostics at GET /api/notifications.

## What V1 does not claim

- SNMPv3 notification output.
- WhatsApp, SMS API, Teams or external email directly from SiteMapper.
- A built Notification Relay service. V1 provides the SiteMapper-side Relay adapter only.
- GSM/LTE gateway integration.
- Hardware data-diode integration.
- Escalation by elapsed unacknowledged time.
- Manual replay/requeue API for terminal FAILED deliveries.
- Customer-specific certification before an endpoint has actually been commissioned and tested.

## Document set

1. [System description](system-description.md) — implemented architecture, runtime components and state model.
2. [Integration contracts](integration-contracts.md) — event schema and connector wire contracts.
3. [Deployment and configuration](deployment-and-configuration.md) — environment variables, profiles, ports and examples.
4. [Security architecture and assurance](security-architecture-and-assurance.md) — trust boundaries, secrets and accepted risks.
5. [Operations and administration](operations-and-administration.md) — runbook, diagnostics and incident handling.
6. [Commissioning and validation](commissioning-and-validation.md) — endpoint prerequisites, evidence and technical acceptance.
7. [UAT addendum](uat-acceptance.md) — formal acceptance cases for the extra.
8. [As-built and scope statement](as-built-and-scope.md) — exact implemented boundary, source paths, tests and known limitations.
9. [Release checklist](release-checklist.md) — production-readiness and rollback checklist.

Design background remains in [Alarm Notification Delivery Architectures](../architecture/alarm-notification-delivery-architectures.md). The design document intentionally contains options that are broader than the V1 implementation; this folder is authoritative for the as-built V1 boundary.

## Capability status

- **Alarm Core:** implemented and independent of external notification channels.
- **Local / Browser:** implemented.
- **Enterprise LAN — Webhook:** implemented, endpoint commissioning pending.
- **Enterprise LAN — Syslog:** implemented, SIEM/NMS commissioning pending.
- **Enterprise LAN — SMTP:** implemented, mail-server commissioning pending.
- **Enterprise LAN — SNMPv2c Trap:** implemented, OID/MIB/NMS commissioning pending.
- **External Relay transport:** implemented on the SiteMapper side, Relay service itself not included.
- **GSM / Out-of-Band:** design only.
- **Data Diode:** design only and requires specialized hardware/security engineering.

## Acceptance rule

A connector is not production-certified merely because the adapter exists. Production acceptance requires the endpoint-specific evidence defined in [Commissioning and Validation](commissioning-and-validation.md) and the sign-off criteria in [UAT Acceptance](uat-acceptance.md).
