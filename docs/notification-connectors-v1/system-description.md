# System Description — Alarm Notification Extra V1

## 1. Purpose

Notification Connectors V1 extends SiteMapper's existing alarm domain with optional delivery adapters. It does not replace the Alarm Engine and does not make Internet connectivity a SiteMapper dependency.

The core invariant is:

> Canonical alarm state is persisted first. Notification delivery is downstream and failure-isolated.

## 2. Implemented architecture

~~~mermaid
flowchart LR
    TEL["Telemetry / Operational Inputs"] --> AE["Alarm Engine"]
    AE --> AR["Alarm Repository"]
    AR --> TR["Canonical Alarm Transition"]
    TR --> NR["Notifying Alarm Repository Decorator"]
    NR --> OB["Notification Outbox"]

    OB --> WK["Notification Dispatcher"]
    WK --> WH["Webhook LAN"]
    WK --> RL["HTTPS Relay"]
    WK --> SY["Syslog"]
    WK --> SM["SMTP LAN"]
    WK --> SN["SNMPv2c Trap"]

    AR --> UI["Alarm Center"]
    UI --> BN["Browser Desktop Alert"]
~~~

The notification layer is attached at the alarm repository infrastructure boundary. The transition is written to the canonical alarm repository before SiteMapper attempts to enqueue or send an external notification.

If notification enqueue fails, SiteMapper records a warning but does not roll back the alarm transition.

## 3. Canonical event mapping

Notification events are emitted only for these canonical transitions:

- transition to ACTIVE → alarm.raised
- transition to ACKNOWLEDGED → alarm.acknowledged
- transition to RESOLVED → alarm.cleared

Other internal transitions do not create an external notification event.

The current alarm domain uses ACTIVE, ACKNOWLEDGED and RESOLVED as its operational transition targets. This is the implemented mapping even where older design material uses conceptual words such as RAISED or CLEARED.

## 4. Notification event

Every event contains:

- stable event ID;
- alarm occurrence ID;
- event type;
- severity;
- alarm code;
- alarm message/name;
- source ID, name and type;
- site and hierarchical location when available;
- latest numeric evidence when available;
- occurrence timestamp;
- actor ID when the transition has an actor.

The notification layer deliberately does not export the entire SiteMapper topology, credentials, user database or internal configuration.

## 5. Durable delivery model

One event can fan out to many connectors. SiteMapper creates one independent delivery record per selected connector.

~~~mermaid
stateDiagram-v2
    [*] --> PENDING
    PENDING --> DISPATCHING
    RETRYING --> DISPATCHING
    DISPATCHING --> DELIVERED
    DISPATCHING --> RETRYING
    DISPATCHING --> FAILED
    DISPATCHING --> DISPATCHING: lease expired / reclaim
~~~

The MongoDB collection is notification_deliveries.

A delivery contains a stable delivery ID, event ID, connector identity/type, embedded event, state, attempt count, next-attempt time, optional lease, optional delivery time and optional last error.

## 6. Delivery semantics

V1 is **at-least-once** at the delivery-worker boundary.

A worker claims a due record and places a 30-second lease on it. If the process dies while the record is DISPATCHING, another worker can reclaim the delivery after the lease expires. Therefore a destination may receive a duplicate after an uncertain crash boundary.

Webhook and Relay consumers must deduplicate using:

- x-sitemapper-delivery-id for the exact connector delivery;
- x-sitemapper-event-id for the canonical alarm event.

## 7. Routing

Routing is configured by canonical alarm severity:

- CRITICAL
- WARNING
- INFO

Each severity maps to zero or more connector IDs.

Each connector may additionally restrict the event types it accepts. When no event filter is supplied, the connector accepts alarm.raised, alarm.acknowledged and alarm.cleared.

Routing is evaluated when the transition is published. Each selected connector gets an independent durable delivery.

## 8. Retry policy

Default runtime values:

- maximum attempts: 6;
- retry delays: 10 s, 30 s, 120 s, 300 s and 900 s;
- worker interval: 5 s;
- batch size: 20;
- worker lease: 30 s.

Temporary failures are retried until the maximum attempt count is reached. Permanent failures transition directly to FAILED.

FAILED is terminal in V1. There is no administrative requeue API yet.

## 9. Local browser notifications

The existing Alarm Center remains the authoritative UI.

The browser feature mirrors newly observed active alarms that are:

- unacknowledged; and
- WARNING or CRITICAL.

The user must explicitly grant browser Notification permission. SiteMapper does not silently request permission.

A browser alert does not create, acknowledge, clear or mutate an alarm. Selecting the desktop notification opens the corresponding SiteMapper alarm detail.

## 10. Runtime lifecycle

When NOTIFICATIONS_ENABLED is false:

- connector configuration is not activated;
- no external deliveries are created;
- the Alarm Engine and Alarm Center continue to operate normally.

When enabled:

1. runtime configuration is validated;
2. connector instances are registered;
3. the notification repository is created;
4. the dispatcher starts on the configured worker interval;
5. pending and retryable deliveries are processed;
6. newly persisted alarm transitions enqueue new deliveries.

The process singleton prevents duplicate notification runtime construction inside one Node.js process.

## 11. Deployment profiles

### LOCAL

Uses the Alarm Center and browser desktop alerts. External connectors may remain disabled.

### ENTERPRISE LAN

Adds one or more of:

- Webhook LAN;
- Syslog;
- SMTP LAN;
- SNMPv2c Trap.

SiteMapper still does not require Internet.

### EXTERNAL RELAY

Uses the RELAY connector from SiteMapper to a segregated HTTPS endpoint. The Relay service, its external credentials and its Internet channels are outside V1.

### OUT-OF-BAND

GSM/LTE, serial gateways and hardware data diodes remain design options only. No V1 adapter claims to implement them.

## 12. Diagnostics

GET /api/notifications requires alarms:read.

The response exposes:

- whether notifications are enabled;
- connector IDs and types;
- up to 100 recent delivery summaries;
- delivery state;
- attempt count;
- next-attempt timestamp;
- delivered timestamp when present;
- last error code/message when present.

The endpoint does not return connector secrets or the full embedded event payload.
