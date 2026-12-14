# Integration Contracts — Notification Connectors V1

## 1. Canonical event contract

The SiteMapper notification event is a JSON-compatible object with this logical form:

```json
{
  "id": "<alarmOccurrenceId>:<transitionId>",
  "alarmId": "<alarmOccurrenceId>",
  "eventType": "alarm.raised",
  "severity": "CRITICAL",
  "alarmCode": "OVERCURRENT",
  "message": "Overcurrent",
  "source": {
    "id": "<targetId>",
    "name": "B3",
    "type": "EQUIPMENT",
    "site": "SITE A",
    "location": "SITE A > ROOM > QDF > B3"
  },
  "measurement": {
    "metric": "CURRENT",
    "value": 48.7,
    "unit": "A",
    "threshold": 45
  },
  "occurredAt": "2026-12-11T15:00:00.000Z",
  "actorId": "<optional actor>"
}
```

Optional fields are omitted when no source path, numeric evidence or actor is available.

Supported eventType values:

- alarm.raised
- alarm.acknowledged
- alarm.cleared

Supported severity values:

- CRITICAL
- WARNING
- INFO

## 2. Stable identifiers and deduplication

Event ID:

<code>&lt;alarmOccurrenceId&gt;:&lt;transitionId&gt;</code>

Delivery ID:

<code>&lt;eventId&gt;:&lt;connectorId&gt;</code>

Because crash recovery is at-least-once, integrations that can cause side effects must deduplicate on one of these stable IDs.

## 3. Webhook contract

Method: POST  
Content-Type: application/json

Required SiteMapper headers:

- x-sitemapper-event-id
- x-sitemapper-delivery-id

Optional authentication:

- Authorization: Bearer &lt;token&gt;
- x-sitemapper-signature: sha256=&lt;hex HMAC&gt;

A connector may use Bearer or HMAC, not both.

For HMAC, the SHA-256 HMAC is calculated over the exact JSON request body bytes with the configured secret.

Response classification:

- any 2xx → delivered;
- 408, 425, 429 → temporary failure;
- any 5xx → temporary failure;
- other non-2xx → permanent failure;
- network exception/timeout → temporary failure.

If present, x-request-id or x-correlation-id from a successful response is treated as a provider message identifier, but V1 diagnostics do not currently persist or expose it.

Default timeout: 5 seconds. Maximum accepted configured timeout: 60 seconds.

## 4. RELAY contract

RELAY uses the same HTTP wire contract as WEBHOOK with stricter configuration requirements:

- URL must be HTTPS;
- either bearerTokenEnv or hmacSecretEnv is mandatory.

RELAY is outbound-only from SiteMapper's application perspective. The notification subsystem provides no inbound remote-control endpoint.

The recommended network property is:

> SiteMapper may initiate the approved TLS session to the Relay; the Relay must not be allowed to initiate a new session toward SiteMapper.

Firewall/ACL enforcement is an infrastructure responsibility and must be evidenced during commissioning.

## 5. Syslog contract

SiteMapper emits an RFC 5424-style line:

```text
<PRI>1 TIMESTAMP HOST sitemapper - ALARM_CODE - JSON_BODY
```

Facility defaults to 16 and is configurable from 0 through 23.

Severity mapping:

- CRITICAL → syslog severity 2
- WARNING → syslog severity 4
- INFO → syslog severity 6

JSON_BODY contains:

- eventId
- alarmId
- eventType
- severity
- alarmCode
- source
- measurement when available
- occurredAt

Transport options:

- udp, default port 514;
- tcp, default port 514;
- tls, default port 6514.

For TLS, certificate verification is enabled. serverName can be specified when the certificate name differs from the host string.

UDP completion means the local socket accepted the datagram. It does **not** prove that a remote Syslog receiver processed the event. If positive delivery acknowledgement is contractually required, use TCP/TLS with receiver-side evidence or a Webhook/Relay integration.

## 6. SMTP contract

Security modes:

- none;
- starttls;
- tls.

Default port:

- 465 for implicit TLS;
- 25 otherwise.

Optional authentication uses SMTP AUTH PLAIN when usernameEnv and passwordEnv are both configured.

The message subject is:

```text
[SiteMapper] [SEVERITY] ALARM_CODE — SOURCE
```

subjectPrefix may replace [SiteMapper].

The text body includes, when available:

- event type;
- severity;
- alarm code and name;
- source;
- site;
- location;
- measurement and threshold;
- occurred timestamp;
- actor;
- alarm ID.

SMTP result handling:

- message accepted with 250 after DATA → delivered;
- SMTP 5xx protocol rejection → permanent failure;
- connection errors, timeouts and non-5xx protocol failures → temporary failure.

The generated Message-ID contains the stable SiteMapper delivery ID, sanitized for use in an email message identifier.

## 7. SNMPv2c Trap contract

V1 emits an SNMPv2c Trap PDU over UDP.

Configuration requires:

- destination host;
- destination port, default 162;
- environment-variable name containing the community;
- notificationOid;
- baseOid.

The OIDs must be supplied/approved during commissioning. SiteMapper does not invent an enterprise/private OID.

Standard varbinds:

- 1.3.6.1.2.1.1.3.0 → sysUpTime
- 1.3.6.1.6.3.1.1.4.1.0 → configured notificationOid

SiteMapper varbinds below baseOid:

- .1 → event ID
- .2 → alarm occurrence ID
- .3 → event type
- .4 → severity
- .5 → alarm code
- .6 → source name
- .7 → source ID
- .8 → occurredAt
- .9 → message
- .10 → measurement value and unit, only when numeric evidence exists

All SiteMapper-specific values are encoded as OCTET STRING.

Because SNMPv2c Trap is UDP and unacknowledged, local socket completion is not proof that the NMS received or processed the trap. Acceptance evidence must be captured at the NMS during commissioning.

## 8. Browser contract

Browser desktop alerts are local UX only.

They mirror a newly observed active alarm when:

- severity is CRITICAL or WARNING;
- acknowledgement is UNACKNOWLEDGED;
- browser Notification permission is granted;
- the alarm was not already in the current browser baseline.

The browser alert is not part of the durable outbox and is not an external-delivery receipt.

## 9. Compatibility and versioning

V1 connector configuration is environment-driven and not a public versioned network API beyond the documented event shape.

Changes that break any of the following require an explicit integration version decision:

- event field meaning;
- header meaning;
- HMAC algorithm/body canonicalization;
- Syslog field placement;
- SNMP varbind OID mapping.

Adding optional JSON fields is expected to be backward-compatible for receivers that ignore unknown fields.
