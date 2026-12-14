# Commissioning and Validation — Notification Connectors V1

## 1. Objective

Commissioning converts an implemented adapter into a customer-accepted integration.

No connector is production-certified until the real destination, route, credentials/OIDs and security controls have been tested.

## 2. Required pre-commissioning data

Capture before enabling external delivery:

- deployment/site identifier;
- connector type;
- destination hostname/IP;
- destination port;
- DNS dependency, if any;
- TLS server name/certificate authority, if any;
- authentication method;
- secret environment-variable names;
- severity routing;
- event-type filter;
- firewall/ACL rule owner;
- customer technical contact;
- evidence storage location.

For SNMP also capture:

- approved notificationOid;
- approved baseOid;
- NMS interpretation/MIB mapping;
- community secret owner;
- destination trap receiver address.

For SMTP also capture:

- sender address;
- recipients;
- security mode;
- relay/auth policy.

## 3. Baseline safety checks

Before connector-specific tests:

1. verify the Alarm Center works with NOTIFICATIONS_ENABLED=false;
2. create or identify a controlled test alarm;
3. verify alarm ACTIVE state persists;
4. acknowledge/resolve according to the test plan;
5. verify alarm history remains correct;
6. enable notifications with only the connector under test routed;
7. verify connector failure never blocks alarm state transitions.

## 4. Webhook commissioning

Test:

- destination reachable;
- expected POST path;
- Content-Type application/json;
- stable event/delivery headers;
- Bearer or HMAC validation when configured;
- one successful 2xx delivery;
- one controlled 4xx rejection;
- one controlled retryable failure or outage;
- duplicate handling using delivery/event ID.

Evidence:

- redacted SiteMapper connector definition;
- receiver request log;
- receiver response status;
- SiteMapper diagnostics showing DELIVERED;
- retry evidence for the outage case.

## 5. Relay commissioning

In addition to Webhook tests:

- verify HTTPS is used;
- verify Relay authentication is mandatory;
- verify SiteMapper cannot directly reach public Internet when that is the target architecture;
- verify Relay → SiteMapper NEW connection is denied;
- verify Relay outbound Internet path is restricted to required services;
- verify external credentials exist only on the Relay.

A SiteMapper-side RELAY adapter pass does not certify the Relay service itself.

## 6. Syslog commissioning

Test:

- correct transport/port;
- receiver parses PRI/version/timestamp;
- severity maps correctly;
- alarmCode is visible;
- JSON body fields are parsed;
- TLS certificate validates if TLS transport is used;
- receiver stores/searches event.

For UDP, destination-side evidence is mandatory because UDP send completion has no receiver acknowledgement.

## 7. SMTP commissioning

Test:

- TCP/TLS connection;
- EHLO accepted;
- STARTTLS upgrade when selected;
- AUTH PLAIN when configured;
- MAIL FROM accepted;
- all RCPT TO accepted;
- DATA accepted with final 250;
- subject/body rendered correctly;
- message reaches the agreed mailbox or downstream relay.

Negative cases:

- invalid recipient;
- invalid credentials;
- unavailable server.

Confirm a 5xx rejection becomes FAILED and a transient connection outage becomes RETRYING.

## 8. SNMPv2c commissioning

Test with the real NMS:

- destination UDP/162 reachable;
- approved community configured;
- notificationOid recognized;
- baseOid varbinds recognized;
- event ID and alarm ID visible;
- severity/alarm code/source visible;
- measurement varbind appears when evidence is numeric;
- alarm.raised, alarm.acknowledged and alarm.cleared are distinguishable.

Evidence must be captured on the NMS because a local UDP send alone is not proof of receipt.

## 9. Browser commissioning

Test from an operator workstation:

- Alarm Center loads;
- desktop-alert button is visible where browser Notification API exists;
- permission can be granted;
- initial existing alarms do not flood as new notifications;
- a newly appearing WARNING or CRITICAL unacknowledged alarm raises one desktop alert;
- selecting it opens the corresponding alarm detail;
- denying browser permission does not affect the Alarm Center.

## 10. Retry and crash recovery

Controlled validation:

1. configure a test endpoint to fail temporarily;
2. create a routed test alarm transition;
3. verify PENDING/DISPATCHING then RETRYING;
4. restore destination;
5. verify eventual DELIVERED;
6. repeat while stopping the application after claim but before confirmed completion if a safe lab can reproduce it;
7. restart;
8. wait for lease expiry;
9. verify reclaim and eventual terminal state;
10. verify destination deduplication if the earlier send was uncertain.

## 11. Cross-connector isolation

With at least two connectors:

- make connector A fail;
- keep connector B healthy;
- generate one event routed to both;
- verify B reaches DELIVERED;
- verify A independently RETRIES/FAILS;
- verify canonical alarm state remains correct.

This test is mandatory for production acceptance because isolation is a central architectural requirement.

## 12. Evidence package

For every commissioned destination retain:

- date/time;
- SiteMapper build/commit;
- redacted configuration;
- network/firewall evidence;
- protocol-specific destination evidence;
- screenshots/logs with customer-sensitive values redacted;
- tested alarm ID/event ID;
- SiteMapper delivery ID;
- result;
- tester;
- customer witness when required.

## 13. Exit criteria

A connector can be marked **COMMISSIONED** only when:

- all mandatory positive tests pass;
- relevant negative/retry tests pass;
- security prerequisites pass;
- customer endpoint evidence exists;
- no secret is embedded in repository/documentation;
- responsibility boundary is agreed;
- UAT cases for the selected profile are signed.

GSM/Data Diode cannot be marked commissioned under V1 because no corresponding adapter/hardware integration is implemented.
