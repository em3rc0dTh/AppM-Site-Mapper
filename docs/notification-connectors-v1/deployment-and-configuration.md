# Deployment and Configuration — Notification Connectors V1

## 1. Default posture

Notifications are disabled by default:

~~~text
NOTIFICATIONS_ENABLED=false
~~~

With this value, SiteMapper alarm generation and management continue normally and no external connector delivery is created.

Enable external delivery only after the destination, routing and security parameters have been commissioned.

## 2. Runtime variables

- NOTIFICATIONS_ENABLED — master switch.
- NOTIFICATION_CONNECTORS_JSON — JSON array of connector definitions.
- NOTIFICATION_ROUTES_JSON — JSON object mapping CRITICAL, WARNING and INFO to connector IDs.
- NOTIFICATION_MAX_ATTEMPTS — default 6; maximum accepted value 100.
- NOTIFICATION_RETRY_DELAYS_MS — comma-separated delay sequence; default 10000,30000,120000,300000,900000.
- NOTIFICATION_WORKER_INTERVAL_MS — default 5000; maximum 60000.
- NOTIFICATION_BATCH_SIZE — default 20; maximum 500.

Production plaintext acknowledgement switches:

- NOTIFICATION_HTTP_PLAINTEXT_ACKNOWLEDGE
- NOTIFICATION_SYSLOG_PLAINTEXT_ACKNOWLEDGE
- NOTIFICATION_SMTP_PLAINTEXT_ACKNOWLEDGE
- NOTIFICATION_SNMP_V2C_ACKNOWLEDGE_PLAINTEXT

These flags document an accepted deployment constraint. They do not add encryption.

## 3. Secret handling

Connector JSON stores the **name of an environment variable**, never the secret value itself.

Example:

~~~json
{
  "id": "nms-snmp",
  "type": "SNMP_V2C",
  "host": "10.20.30.50",
  "communityEnv": "NOTIFICATION_SNMP_COMMUNITY",
  "notificationOid": "1.3.6.1.4.1.99999.1.0.1",
  "baseOid": "1.3.6.1.4.1.99999.1.1"
}
~~~

Then:

~~~text
NOTIFICATION_SNMP_COMMUNITY=<runtime secret>
~~~

Do not commit real communities, passwords, bearer tokens or HMAC secrets.

## 4. Common connector fields

Every connector requires:

- id — 1 to 64 characters; letters, numbers, dot, underscore and hyphen after the first character.
- type — WEBHOOK, RELAY, SYSLOG, SMTP or SNMP_V2C.

Optional common fields:

- enabled — false removes the connector from the active registry.
- events — array containing any of alarm.raised, alarm.acknowledged, alarm.cleared.

When events is omitted, all three event types are accepted.

Connector IDs must be unique.

## 5. WEBHOOK

Example:

~~~json
{
  "id": "noc-webhook",
  "type": "WEBHOOK",
  "url": "https://nms.internal.example/alarm-events",
  "timeoutMs": 5000,
  "hmacSecretEnv": "NOTIFICATION_WEBHOOK_HMAC_SECRET"
}
~~~

Fields:

- url — HTTP or HTTPS.
- timeoutMs — default 5000, maximum 60000.
- bearerTokenEnv — optional.
- hmacSecretEnv — optional.

Bearer and HMAC are mutually exclusive.

In production, an HTTP URL requires NOTIFICATION_HTTP_PLAINTEXT_ACKNOWLEDGE=true. Prefer HTTPS even inside the LAN when the receiving system supports it.

## 6. RELAY

Example:

~~~json
{
  "id": "external-relay",
  "type": "RELAY",
  "url": "https://relay.dmz.example:8443/v1/events",
  "hmacSecretEnv": "NOTIFICATION_RELAY_HMAC_SECRET"
}
~~~

Requirements:

- HTTPS is mandatory.
- bearerTokenEnv or hmacSecretEnv is mandatory.

The Relay endpoint should be reachable from SiteMapper through an explicit firewall rule. SiteMapper itself should not require a default Internet route.

## 7. SYSLOG

Example:

~~~json
{
  "id": "soc-syslog",
  "type": "SYSLOG",
  "host": "siem.internal.example",
  "port": 6514,
  "transport": "tls",
  "facility": 16,
  "serverName": "siem.internal.example"
}
~~~

Fields:

- host — required.
- transport — udp, tcp or tls; default udp.
- port — default 514, or 6514 for tls.
- facility — default 16, range 0 to 23.
- serverName — optional TLS SNI/certificate name.

In production, udp or tcp requires NOTIFICATION_SYSLOG_PLAINTEXT_ACKNOWLEDGE=true.

## 8. SMTP

Example:

~~~json
{
  "id": "mail-lan",
  "type": "SMTP",
  "host": "smtp.internal.example",
  "port": 587,
  "security": "starttls",
  "serverName": "smtp.internal.example",
  "from": "sitemapper@internal.example",
  "to": ["noc@internal.example"],
  "usernameEnv": "NOTIFICATION_SMTP_USERNAME",
  "passwordEnv": "NOTIFICATION_SMTP_PASSWORD",
  "subjectPrefix": "[SiteMapper]"
}
~~~

Fields:

- security — none, starttls or tls.
- from — required.
- to — non-empty recipient array.
- usernameEnv/passwordEnv — both or neither.
- subjectPrefix — optional, maximum 80 characters after sanitization.

In production, security=none requires NOTIFICATION_SMTP_PLAINTEXT_ACKNOWLEDGE=true.

## 9. SNMP_V2C

Example:

~~~json
{
  "id": "nms-snmp",
  "type": "SNMP_V2C",
  "host": "10.20.30.50",
  "port": 162,
  "communityEnv": "NOTIFICATION_SNMP_COMMUNITY",
  "notificationOid": "1.3.6.1.4.1.99999.1.0.1",
  "baseOid": "1.3.6.1.4.1.99999.1.1"
}
~~~

Do not use the example enterprise number in production. The customer or product owner must provide the approved private-enterprise/MIB mapping.

Production SNMPv2c requires NOTIFICATION_SNMP_V2C_ACKNOWLEDGE_PLAINTEXT=true because community-based SNMPv2c has no transport encryption.

## 10. Routes

Example:

~~~json
{
  "CRITICAL": ["noc-webhook", "soc-syslog", "mail-lan", "nms-snmp"],
  "WARNING": ["soc-syslog", "mail-lan"],
  "INFO": []
}
~~~

Every referenced connector ID must exist and be enabled. Unknown route IDs fail configuration validation.

## 11. Recommended profiles

### LOCAL ONLY

~~~text
NOTIFICATIONS_ENABLED=false
~~~

Browser notifications remain available through the Alarm Center because they mirror the alarm snapshot and do not use the external connector runtime.

### ENTERPRISE LAN

Enable only customer-owned endpoints. Example policy:

- CRITICAL → SNMP + Syslog + SMTP
- WARNING → Syslog + SMTP
- INFO → Syslog or no external delivery

### EXTERNAL RELAY

Use a RELAY connector with HTTPS and HMAC/Bearer authentication. Keep third-party credentials on the Relay, not SiteMapper.

## 12. Network ports

Typical outbound flows from SiteMapper:

- Webhook/Relay → destination TCP 443 or commissioned application port.
- Syslog UDP/TCP → 514.
- Syslog TLS → 6514.
- SMTP → 25, 465 or 587 according to server policy.
- SNMPv2c Trap → UDP 162.

The exact firewall matrix must use the commissioned destination addresses, not broad network ranges.

## 13. Persistence requirement

For a durable production outbox, use the MongoDB persistence mode used by the deployed SiteMapper stack.

Memory persistence is for development/testing. It does not provide durable recovery across process restart.

## 14. Startup and configuration failure

When notifications are enabled, invalid connector JSON or invalid connector security settings can prevent notification runtime initialization. The application logs notification.runtime.initialization_failed.

The Alarm Engine remains conceptually independent, but production deployment must treat a notification-runtime startup error as a commissioning defect for the Alarm Extra.

## 15. Safe rollback

To stop all external notification delivery without modifying alarm rules:

~~~text
NOTIFICATIONS_ENABLED=false
~~~

Restart the SiteMapper application using the normal deployment procedure.

This does not delete canonical alarms. It stops creation/processing of external notification deliveries while disabled.

Do not delete notification_deliveries as a rollback mechanism.
