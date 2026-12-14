# Security Architecture and Assurance — Notification Connectors V1

## 1. Security objective

The Alarm Extra must expand notification reach without turning SiteMapper into an Internet-facing notification platform.

Primary security properties:

- Alarm processing remains local.
- External connectors are outbound-only from the notification subsystem.
- Secrets stay in runtime environment variables.
- The exported event is minimized.
- A failed or hostile destination cannot mutate canonical alarm state.
- Internet access is not a SiteMapper requirement.

## 2. Trust boundaries

```mermaid
flowchart LR
    OT["SiteMapper / OT"] -->|"approved outbound event"| LAN["Customer LAN endpoint"]
    OT -->|"HTTPS only"| DMZ["Optional Relay / DMZ"]
    DMZ --> WAN["External services"]

    WAN -. "DENY direct ingress" .-> OT
    DMZ -. "DENY new session" .-> OT
```

For an External Relay profile, the desired firewall property is **no initiation from Relay toward SiteMapper**. TCP response traffic for a SiteMapper-initiated session is expected.

## 3. No remote control surface

The notification subsystem exposes no command API for:

- acknowledging alarms;
- clearing alarms;
- changing thresholds;
- changing topology;
- executing commands;
- administering SiteMapper.

GET /api/notifications is diagnostic read-only and requires alarms:read.

## 4. Payload minimization

The event can include alarm identity, severity, source, location and numeric evidence. It does not intentionally include:

- passwords;
- SNMP communities;
- bearer tokens;
- HMAC secrets;
- user password material;
- complete SiteMapper topology;
- arbitrary equipment credentials.

The diagnostics endpoint returns delivery metadata and error summaries, not full event payloads or secrets.

## 5. Secret model

Secret-bearing connector fields contain environment-variable **names**, not values.

Examples:

- bearerTokenEnv
- hmacSecretEnv
- usernameEnv
- passwordEnv
- communityEnv

Operational controls:

- inject secrets at runtime;
- keep local environment files ignored;
- restrict file/process environment access;
- rotate destination credentials according to customer policy;
- never copy production secrets into documentation, tickets or screenshots.

## 6. Transport security

### Webhook

HTTPS is preferred. Production HTTP requires an explicit acknowledgement flag.

Bearer authentication and HMAC-SHA256 are supported.

### Relay

HTTPS is mandatory and authentication is mandatory.

### Syslog

TLS is supported and verifies the server certificate. Plain UDP/TCP requires explicit production acknowledgement.

### SMTP

STARTTLS and implicit TLS verify the server certificate. Plain SMTP requires explicit production acknowledgement.

### SNMPv2c

SNMPv2c is community-based and unencrypted. Production use requires explicit acknowledgement. V1 does not implement SNMPv3 Trap output.

## 7. HMAC integrity

When configured, x-sitemapper-signature contains:

```text
sha256=<hex HMAC-SHA256 over the exact JSON body>
```

The receiver must calculate the HMAC over the raw request body before parsing/re-serializing JSON.

HMAC protects integrity/authenticity between peers that protect the shared secret. It does not replace TLS confidentiality.

## 8. Configuration trust

Connector destinations are operator-controlled configuration. V1 validates protocols and field shapes but does not maintain a product-level network allowlist.

Therefore:

- production connector configuration must be change-controlled;
- Webhook/Relay URLs must be reviewed;
- DNS resolution and firewall egress should prevent unintended destinations;
- do not allow untrusted application users to write connector configuration.

## 9. Failure isolation

The canonical alarm transition is persisted before notification enqueue.

If a connector is unavailable or returns an error:

- alarm creation remains valid;
- acknowledgement remains valid;
- resolution remains valid;
- the delivery gets its own retry/failure state.

This prevents a notification destination from becoming a transactional dependency of the Alarm Engine.

## 10. At-least-once implications

Crash recovery can cause duplicate delivery.

Security/operational implication:

- receivers must make side effects idempotent;
- never use a notification delivery as an unauthenticated command trigger;
- deduplicate using the stable delivery/event IDs.

## 11. Relay hardening requirements

A production Relay is outside the V1 codebase, but a commissioned deployment should require:

- separate OT-facing and WAN/DMZ-facing interfaces where applicable;
- IP forwarding disabled;
- no generic OT-to-WAN NAT;
- minimal listening port set;
- TLS certificate validation;
- protected external credentials;
- persistent queue;
- bounded logs;
- patching and vulnerability management;
- firewall rule showing Relay → SiteMapper NEW is denied.

## 12. Data diode boundary

A firewall/ACL creates logical trust-direction control, not physical one-way communication.

If the requirement is that no external system can physically transmit traffic back toward OT, a hardware data diode is a separate cybersecurity architecture. V1 does not claim to implement it.

## 13. Browser permission

Desktop alerts use the browser Notification API and require explicit user permission.

A denied browser permission is not an alarm failure. The Alarm Center remains available.

## 14. Security commissioning evidence

Before production sign-off collect:

- connector configuration with secrets redacted;
- firewall/ACL evidence;
- TLS certificate/hostname evidence where used;
- destination-side event evidence;
- explicit risk acceptance for any plaintext transport;
- proof that Internet cannot directly reach SiteMapper;
- proof that the notification destination cannot mutate SiteMapper alarm state.

## 15. Known security limitations

- SNMPv3 Trap output is not implemented.
- Destination allowlisting is delegated to configuration governance/firewall.
- HMAC key rotation has no dual-key overlap mechanism.
- No dedicated connector-admin UI/RBAC exists in V1; configuration is deployment-level.
- FAILED deliveries have no self-service replay endpoint.
