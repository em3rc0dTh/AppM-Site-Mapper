# SiteMapper Notification Connectors V1

**Status:** implementation branch only.  
**Scope:** general SiteMapper line.  
**Telxius:** not part of the closed Telxius baseline or UAT v1.3.

## Runtime boundary

Alarm transitions are canonical first. Notification delivery is attached through an infrastructure decorator around the alarm repository. The transition is persisted before notification delivery is enqueued.

A connector or configuration failure cannot roll back an alarm transition.

## Implemented software paths

- **Air-gapped local:** existing Alarm Center plus browser desktop notification for new WARNING/CRITICAL alarms when browser permission was already granted.
- **Customer infrastructure:** Webhook LAN, SNMPv2c Trap, Syslog, SMTP LAN.
- **WAN Relay:** HTTPS RELAY connector with bearer or HMAC authentication.
- **Out-of-band GSM / Data Diode:** intentionally not emulated. These require selected hardware and a commissioned device/protocol contract.

## Durable outbox

MongoDB deployments use the notification_deliveries collection. Memory mode follows the existing development/test-only persistence policy.

Each canonical alarm transition creates one independent delivery per routed connector.

Delivery states are PENDING -> DISPATCHING -> DELIVERED, or RETRYING, or FAILED.

A failed SMTP delivery does not block SNMP, Syslog, Webhook, Relay, the local Alarm Center, or the canonical alarm itself.

Worker claims use expiring leases. If a process dies while a delivery is DISPATCHING, a later worker reclaims it after lease expiry. Delivery therefore follows at-least-once semantics; downstream Webhook/Relay consumers should deduplicate using the stable SiteMapper delivery/event identifiers.

## Configuration

NOTIFICATIONS_ENABLED=false is the default.

Connector definitions are supplied in NOTIFICATION_CONNECTORS_JSON. Routes are supplied by severity in NOTIFICATION_ROUTES_JSON.

Secrets are referenced by environment-variable name from connector configuration. Secret values do not enter alarm events or delivery diagnostics.

Example development shape:

    NOTIFICATIONS_ENABLED=true
    NOTIFICATION_CONNECTORS_JSON=[{"id":"noc-webhook","type":"WEBHOOK","url":"http://10.20.30.15/api/alarms"},{"id":"soc-syslog","type":"SYSLOG","host":"10.20.30.30","port":514,"transport":"udp","facility":16},{"id":"mail-lan","type":"SMTP","host":"10.20.10.15","port":25,"security":"none","from":"sitemapper@client.local","to":["noc@client.local"]},{"id":"nms-snmp","type":"SNMP_V2C","host":"10.20.30.50","port":162,"communityEnv":"NOTIFICATION_SNMP_COMMUNITY","notificationOid":"<commissioned OID>","baseOid":"<commissioned OID>"}]
    NOTIFICATION_ROUTES_JSON={"CRITICAL":["noc-webhook","soc-syslog","mail-lan","nms-snmp"],"WARNING":["soc-syslog","mail-lan"],"INFO":[]}

The SNMP enterprise/private OID is intentionally not invented by SiteMapper. It must be commissioned for the customer/NMS.

## Security

- RELAY requires HTTPS and either bearer-token or HMAC authentication.
- Production plaintext transports require an explicit acknowledgement environment flag. That flag records an accepted deployment constraint; it does not make plaintext secure.
- SiteMapper exposes no command ingress through the notification subsystem.
- HTTP payloads carry the minimum alarm event, not the complete topology or credentials.
- SMTP credentials, HMAC secrets, bearer tokens and SNMP communities are runtime secrets.
- Browser notifications never create or acknowledge alarms. They only mirror newly observed active alarms.

## Diagnostics

GET /api/notifications requires alarms:read.

It returns connector identifiers/types and recent delivery states. It does not return connector secrets or event payload contents.

## Commissioning still required

No external connector is production-certified merely because the adapter exists.

Before production use:

- SMTP must be tested against the selected mail server.
- SNMP requires approved enterprise/private OIDs or customer MIB mapping and NMS acceptance.
- Syslog requires SIEM field mapping and transport agreement.
- Webhook requires destination/authentication agreement.
- Relay requires firewall/ACL evidence and trust-boundary validation.
- GSM/Data Diode require actual hardware selection and protocol validation.
