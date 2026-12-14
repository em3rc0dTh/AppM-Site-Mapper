# Release Checklist — Notification Connectors V1

Use this checklist before declaring a customer deployment of the Alarm Extra production-ready.

## Scope and governance

- [ ] Selected deployment profile is documented.
- [ ] Telxius/UAT v1.3 is not being implicitly amended.
- [ ] Customer responsibility boundary is written.
- [ ] Only purchased/approved connectors are enabled.
- [ ] Out-of-scope items are explicitly listed.

## Alarm-core safety

- [ ] Alarm generation works with NOTIFICATIONS_ENABLED=false.
- [ ] ACK works without external connectors.
- [ ] Clear/resolution works without external connectors.
- [ ] Historical alarm evidence remains available.
- [ ] Connector outage does not mutate alarm state.

## Persistence

- [ ] Production persistence is MongoDB, not memory mode.
- [ ] notification_deliveries indexes exist.
- [ ] Retry behavior is configured.
- [ ] Lease recovery is validated.
- [ ] Retention approach for notification_deliveries is agreed.
- [ ] Backup/restore procedure covers the deployment's canonical data.

## Configuration

- [ ] Connector IDs are unique.
- [ ] Routes reference valid enabled connector IDs.
- [ ] Event filters are intentional.
- [ ] Retry/max-attempt values are approved.
- [ ] Secrets are referenced by environment-variable name.
- [ ] No real secrets are committed.
- [ ] NOTIFICATIONS_ENABLED is explicitly set.

## Webhook / Relay

- [ ] Destination URL/path approved.
- [ ] HTTPS used where required.
- [ ] Relay is HTTPS.
- [ ] Relay authentication configured.
- [ ] HMAC/Bearer receiver validation tested.
- [ ] Receiver deduplicates stable IDs if side effects exist.
- [ ] Firewall rule is destination-specific.

## Syslog

- [ ] Transport/port agreed.
- [ ] Facility agreed.
- [ ] Severity mapping accepted.
- [ ] TLS certificate verified when TLS is selected.
- [ ] SIEM parsing/search evidence captured.
- [ ] Plain transport risk accepted if used.

## SMTP

- [ ] Security mode agreed.
- [ ] Sender/recipients approved.
- [ ] TLS certificate verified where used.
- [ ] Authentication tested if configured.
- [ ] Positive delivery/relay evidence captured.
- [ ] Plain SMTP risk accepted if used.

## SNMPv2c

- [ ] Customer-approved notificationOid exists.
- [ ] Customer-approved baseOid exists.
- [ ] Community secret injected at runtime.
- [ ] NMS varbind mapping accepted.
- [ ] NMS-side trap evidence captured.
- [ ] SNMPv2c plaintext risk accepted.
- [ ] Requirement does not actually mandate SNMPv3.

## Browser

- [ ] Operator browser supports Notification API.
- [ ] Permission opt-in tested.
- [ ] WARNING/CRITICAL behavior accepted.
- [ ] Browser denial does not affect Alarm Center.

## Security

- [ ] No direct inbound Internet path to SiteMapper.
- [ ] Relay cannot initiate NEW connections toward SiteMapper when Relay profile is used.
- [ ] External credentials are not stored in SiteMapper when the Relay is responsible for them.
- [ ] Plaintext acknowledgement flags match approved risks.
- [ ] Diagnostics access tested with authorized and unauthorized accounts.
- [ ] Configuration change access is restricted operationally.

## Validation

- [ ] Feature-specific unit tests pass.
- [ ] Repository typecheck/lint/format pass.
- [ ] Repository integration/system certification pass.
- [ ] Customer-specific commissioning tests pass.
- [ ] Cross-connector isolation test passes.
- [ ] Retry test passes.
- [ ] Restart/lease-recovery test passes where practical.
- [ ] UAT addendum signed.

## Rollback

- [ ] Team knows how to set NOTIFICATIONS_ENABLED=false.
- [ ] Rollback does not require deleting alarms or outbox data.
- [ ] Previous deployment/configuration is recoverable.
- [ ] Destination owners know the rollback window.
- [ ] Post-rollback Alarm Center validation is planned.

## Release statement

Do not label the Alarm Extra **production-certified** until both repository validation and endpoint-specific commissioning/UAT are complete.
