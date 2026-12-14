# UAT Addendum — Alarm Notification Extra V1

**Document type:** standalone User Acceptance Test addendum for the SiteMapper Alarm Extra.  
**Contract boundary:** this document does not amend the closed Telxius UAT v1.3.

## 1. Preconditions

- Approved SiteMapper build is deployed.
- Canonical alarm generation is already functional.
- The selected notification profile has been configured.
- Customer endpoint(s) are available.
- Test identities and destinations are approved.
- Secrets are injected at runtime and are not written into the evidence package.
- A controlled method exists to create/acknowledge/resolve a test alarm.

## 2. Acceptance cases

### UAT-NOTIF-001 — Alarm independence

**Action:** make all external connectors unavailable, then create a test alarm.  
**Expected:** alarm becomes ACTIVE and remains visible/persisted. External failure does not prevent alarm creation.

### UAT-NOTIF-002 — Acknowledgement independence

**Action:** with a connector unavailable, acknowledge the test alarm.  
**Expected:** alarm acknowledgement succeeds and is recorded even if delivery retries/fails.

### UAT-NOTIF-003 — Clear independence

**Action:** resolve the alarm condition while a connector is unavailable.  
**Expected:** canonical alarm becomes RESOLVED; notification state remains independent.

### UAT-NOTIF-004 — Durable fan-out

**Action:** route one CRITICAL event to two or more connectors.  
**Expected:** one independent delivery exists per selected connector.

### UAT-NOTIF-005 — Connector isolation

**Action:** fail one connector while another remains healthy.  
**Expected:** healthy connector DELIVERED; failed connector RETRYING/FAILED; alarm state unchanged.

### UAT-NOTIF-006 — Retry

**Action:** temporarily fail a retry-capable destination, then restore it.  
**Expected:** delivery enters RETRYING and later becomes DELIVERED within configured retry policy.

### UAT-NOTIF-007 — Runtime restart recovery

**Action:** restart SiteMapper with due/pending notification work.  
**Expected:** durable work survives; expired leases are reclaimable; delivery eventually reaches a valid terminal/retry state.

### UAT-NOTIF-008 — Browser desktop alert

**Action:** grant browser permission and create a new WARNING or CRITICAL unacknowledged alarm.  
**Expected:** desktop alert appears; selecting it opens the matching alarm.

### UAT-NOTIF-009 — Browser denial safety

**Action:** deny browser notification permission.  
**Expected:** Alarm Center remains fully usable and alarm persistence is unaffected.

### UAT-NOTIF-010 — Webhook/Relay contract

**Applicable when selected.**  
**Expected:** receiver obtains valid JSON plus stable event/delivery headers and configured authentication.

### UAT-NOTIF-011 — Syslog contract

**Applicable when selected.**  
**Expected:** SIEM/NMS receives and parses severity, alarm code, source and timestamp.

### UAT-NOTIF-012 — SMTP contract

**Applicable when selected.**  
**Expected:** commissioned SMTP server accepts and delivers/relays the message with correct alarm identity and severity.

### UAT-NOTIF-013 — SNMPv2c contract

**Applicable when selected.**  
**Expected:** NMS captures the trap and maps the approved notificationOid/baseOid varbinds.

### UAT-NOTIF-014 — Diagnostics access

**Action:** access GET /api/notifications with an account that has alarms:read.  
**Expected:** connector/delivery summary is visible without secrets or full event payload.

### UAT-NOTIF-015 — Unauthorized diagnostics

**Action:** request diagnostics without a valid authorized session.  
**Expected:** request is rejected.

### UAT-NOTIF-016 — Disabled mode

**Action:** set NOTIFICATIONS_ENABLED=false and restart.  
**Expected:** Alarm Engine/Alarm Center continue to operate; no external connector runtime is active.

## 3. Profile-specific acceptance

### LOCAL

Mandatory: 001, 002, 003, 008, 009, 016.

### ENTERPRISE LAN

Mandatory: LOCAL cases plus 004, 005, 006, 007, 014, 015 and every selected connector case 010–013.

### EXTERNAL RELAY

Mandatory: ENTERPRISE cases plus Relay firewall/trust-boundary evidence from commissioning.

### OUT-OF-BAND

Not acceptable under V1. Requires a separate implemented adapter/hardware scope and its own UAT.

## 4. Acceptance evidence record

For each executed case record:

- case ID;
- date/time;
- environment/site;
- SiteMapper commit/build;
- alarm ID;
- event ID;
- delivery ID(s);
- connector(s);
- evidence reference;
- result PASS/FAIL;
- tester;
- customer witness/comments.

## 5. Acceptance statement

Suggested sign-off:

> The undersigned accept that the selected SiteMapper Alarm Notification Extra profile has demonstrated the UAT cases marked applicable in this document. Acceptance covers delivery only to the agreed integration endpoint(s). Downstream customer/corporate distribution beyond that boundary is excluded unless explicitly listed in the project scope.

Customer representative:

Name: ______________________________  
Role: ______________________________  
Date: ______________________________  
Signature: __________________________

Supplier representative:

Name: ______________________________  
Role: ______________________________  
Date: ______________________________  
Signature: __________________________
