# Operations and Administration — Notification Connectors V1

## 1. Operational model

Operators manage alarms in the existing SiteMapper Alarm Center.

Notification connectors are delivery infrastructure. They do not change the meaning of an alarm.

Always distinguish:

- **Alarm state** — active/acknowledged/resolved in the alarm domain.
- **Delivery state** — pending/dispatching/retrying/delivered/failed for one connector.

## 2. Enabling desktop alerts

In Alarm Center:

1. select **Enable desktop alerts**;
2. accept the browser permission prompt;
3. leave SiteMapper open in the browser session used by the operator.

Desktop alerts are generated for newly observed WARNING/CRITICAL active unacknowledged alarms.

If permission is denied, browser settings must be used to change the site permission. SiteMapper cannot override a browser-level denial.

## 3. Notification diagnostics

Authenticated users with alarms:read can request:

```text
GET /api/notifications
```

Expected top-level information:

- enabled;
- connectors;
- recent.

Use this endpoint to answer:

- Is the notification runtime enabled?
- Which connector IDs/types are loaded?
- Are recent deliveries DELIVERED, RETRYING or FAILED?
- How many attempts have occurred?
- What is the next retry time?
- What was the last error?

## 4. Delivery states

### PENDING

The delivery was durably created and is waiting to be claimed.

### DISPATCHING

A worker owns the delivery under a short lease.

A DISPATCHING record whose lease expires is recoverable and can be reclaimed.

### RETRYING

A temporary failure occurred. nextAttemptAt determines when it can run again.

### DELIVERED

The connector reported the delivery as successful according to its protocol-specific contract.

### FAILED

A permanent failure occurred or the maximum attempt count was reached.

FAILED is terminal in V1; there is no administrative replay API.

## 5. Common errors

### WEBHOOK_SECRET_MISSING

The connector references a Bearer/HMAC environment variable that has no value.

Action: correct secret injection and restart using the normal deployment change procedure.

### WEBHOOK_HTTP_4xx

Most non-retryable 4xx responses become permanent failures.

Action: validate path, authentication, request contract and receiver policy.

### WEBHOOK_HTTP_408 / 425 / 429 / 5xx

Temporary failure.

Action: inspect receiver availability/rate limits. SiteMapper retries automatically.

### WEBHOOK_UNAVAILABLE

Network, DNS, TLS or timeout failure.

Action: test route, DNS, certificate chain, firewall and endpoint health.

### SYSLOG_UNAVAILABLE

Socket/TLS delivery could not complete.

Action: check destination, transport, port and certificate if TLS is used.

### SMTP_5xx

Permanent SMTP protocol rejection.

Action: correct sender/recipient/authentication/policy before generating new alarm events.

### SMTP_UNAVAILABLE

Connection or transport problem.

Action: check mail server route, TLS mode, port and credentials.

### SNMP_COMMUNITY_MISSING

The configured community environment variable is absent.

Action: inject the commissioned secret; never place the value inside connector JSON.

### SNMP_ENCODING_FAILED

OID or packet encoding failed.

Action: validate the approved numeric notificationOid/baseOid.

### SNMP_UNAVAILABLE

Local UDP send failed/timed out.

Action: check route, firewall and destination. Remember that a successful UDP send still requires NMS-side evidence for true receipt.

## 6. Destination outage runbook

When a destination is down:

1. confirm the canonical alarm still appears in Alarm Center;
2. check GET /api/notifications;
3. identify the affected connector only;
4. verify deliveries move to RETRYING;
5. restore the destination/network;
6. verify a later attempt becomes DELIVERED;
7. verify other connectors continued independently.

Do not change alarm state to compensate for a notification outage.

## 7. Process restart runbook

After an application restart:

1. verify SiteMapper is healthy;
2. verify GET /api/notifications returns enabled=true when expected;
3. check pending/retrying deliveries;
4. allow expired DISPATCHING leases to be reclaimed;
5. verify destination-side evidence for any delivery around the crash boundary because duplicates are possible.

## 8. Disabling the extra

Set:

```text
NOTIFICATIONS_ENABLED=false
```

and restart through the approved deployment procedure.

This is the preferred emergency stop for external delivery.

Do not disable alarm generation and do not delete the alarm repository.

## 9. Changing routes

Treat connector/routing changes as deployment configuration changes:

1. document the requested change;
2. verify connector ID uniqueness;
3. verify every route references an enabled connector;
4. verify secrets exist;
5. validate transport/firewall prerequisites;
6. restart;
7. check runtime diagnostics;
8. execute a controlled commissioning alarm/event.

## 10. Monitoring recommendations

At minimum monitor:

- notification runtime initialization errors;
- count of RETRYING deliveries;
- count of FAILED deliveries;
- oldest PENDING/RETRYING age;
- repeated destination error code;
- destination certificate expiry where applicable;
- NMS/SIEM/SMTP receiver health outside SiteMapper.

V1 exposes recent delivery diagnostics but does not yet provide a dedicated notification metrics endpoint/dashboard.

## 11. Retention

V1 does not implement a dedicated purge policy for notification_deliveries.

Operational deployment must define retention/cleanup before long-running high-volume production use. Any cleanup must preserve enough evidence for incident review and contractual acceptance.

Do not manually purge during an active incident.

## 12. Responsibility boundary

SiteMapper operations owns:

- alarm generation;
- event creation;
- durable connector delivery attempt;
- delivery state up to the commissioned endpoint.

Customer infrastructure owns downstream behavior after the agreed integration point, unless a separate Relay/managed-notification scope says otherwise.
