# As-Built and Scope Statement — Notification Connectors V1

## 1. Identification

Product: SiteMapper  
Feature: Alarm Notification Extra / Notification Connectors V1  
Canonical documentation branch: feat/notification-connectors-v1  
Implementation source baseline: release/full-current-20261211  
Implementation merge commit: b4249e35d950033b9900fb7799bfd6d3d67ff0b2  
Original implementation PR: #307

The dedicated documentation branch is intentionally separate from main and from the Telxius one-off branch.

## 2. Repository branch position at branch creation

On 2026-12-14:

- main: fbfa68db9cab4fda061a17a5aea347d735d8b1eb
- release/full-current-20261211: b4249e35d950033b9900fb7799bfd6d3d67ff0b2
- release/telxius-testfarm-oneoff-20261211: 53e8003a9835ee2e8f06daed8f7003fae3c8fc01
- feat/notification-connectors-v1: created from release/full-current-20261211

At that moment the general release was two commits ahead of main. The Telxius branch was separate/diverged and was not used as the base for this Alarm Extra branch.

## 3. Implemented source inventory

Domain/application:

- src/modules/notification/domain/entities.ts
- src/modules/notification/application/notification-connector.ts
- src/modules/notification/application/notification-repository.ts
- src/modules/notification/application/notification-service.ts

Infrastructure:

- src/modules/notification/infrastructure/notification-config.ts
- src/modules/notification/infrastructure/notification-repository-factory.ts
- src/modules/notification/infrastructure/memory-notification-repository.ts
- src/modules/notification/infrastructure/mongo-notification-repository.ts
- src/modules/notification/infrastructure/notifying-alarm-repository.ts
- src/modules/notification/infrastructure/connector-registry.ts
- src/modules/notification/infrastructure/notification-runtime.ts

Connectors:

- connectors/webhook-connector.ts
- connectors/syslog-connector.ts
- connectors/smtp-connector.ts
- connectors/snmp-v2c-connector.ts

UI/API:

- src/components/alarm/use-alarm-snapshot.ts
- src/components/alarm/alarm-center.tsx
- src/app/api/notifications/route.ts

Persistence/bootstrap/configuration:

- notification_deliveries MongoDB indexes
- .env.example notification variables
- instrumentation startup for enabled notification runtime

## 4. Implemented tests

Feature-specific tests include:

- tests/unit/notification-dispatcher.test.ts
- tests/unit/notifying-alarm-repository.test.ts
- tests/unit/snmp-notification-encoder.test.ts

The implementation branch was also validated through the repository's broader CI gates before merge, including typecheck, lint, formatting, unit/integration tests, system certification, build, dependency audit, clean-machine/one-kick and HTTP/Mongo acceptance.

Customer-specific connector interoperability is **not** proven by repository CI. It requires commissioning against real customer endpoints.

## 5. Implemented boundary

### Implemented

- Browser desktop alert mirror.
- Durable notification outbox in MongoDB.
- Memory repository for development/test mode.
- Severity routing.
- Event-type filtering.
- Retry and max-attempt policy.
- Worker lease/recovery.
- Webhook.
- HTTPS Relay client mode.
- Syslog UDP/TCP/TLS.
- SMTP none/STARTTLS/TLS with optional AUTH PLAIN.
- SNMPv2c Trap encoder/sender.
- Read-only notification diagnostics.

### Not implemented

- SNMPv3 Trap sender.
- MQTT notification adapter.
- WhatsApp adapter inside SiteMapper.
- SMS API adapter inside SiteMapper.
- Teams adapter inside SiteMapper.
- Notification Relay server/application.
- GSM/LTE gateway adapter.
- Serial/USB out-of-band gateway adapter.
- Data-diode hardware/protocol adapter.
- Time-based escalation workflows.
- Manual requeue endpoint.
- Dedicated notification metrics dashboard.
- Delivery retention/purge job.
- Connector administration UI.

## 6. Design-to-build reconciliation

The broader architecture document describes four deployment architectures.

V1 realizes:

- Architecture B / Air-Gapped: local Alarm Center + browser desktop alerts.
- Architecture C / Customer Infrastructure: Webhook, Syslog, SMTP LAN and SNMPv2c.
- Architecture A / Relay: SiteMapper-side authenticated HTTPS Relay delivery only.
- Architecture D / Out-of-Band: not implemented.
- Data Diode: not implemented.

Therefore the architecture document is a product design envelope; this as-built statement is the authority for what V1 software actually contains.

## 7. Telxius boundary

This Alarm Extra:

- does not change the closed Telxius UAT v1.3;
- does not claim that Telxius purchased or accepted these integrations;
- does not require merging the Telxius one-off branch;
- must have its own acceptance evidence when sold or deployed.

## 8. Known limitations

- FAILED deliveries are terminal without a replay API.
- SNMPv2c is unencrypted and unacknowledged.
- Syslog UDP is unacknowledged.
- Browser desktop alerts are not durable outbox deliveries.
- Webhook/Relay destination allowlisting is enforced operationally/network-side, not by a built-in allowlist.
- No automatic retention exists for notification_deliveries.
- Relay server and external channels are separate future/optional components.
- Endpoint-specific commissioning remains mandatory.

## 9. Change-control rule

Any future V2 change that adds new external channels, command ingress, escalation or a Relay server must update at least:

- this as-built statement;
- integration contracts;
- security architecture;
- deployment/configuration;
- operations;
- commissioning;
- UAT;
- release checklist.
