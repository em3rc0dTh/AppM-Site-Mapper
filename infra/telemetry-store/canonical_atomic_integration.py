"""Real PostgreSQL integration for P1/P2 canonical telemetry.

Runs only against the disposable TimescaleDB used by CI.
"""

import importlib
import os
import uuid
import unittest
from datetime import datetime, timezone, timedelta

import psycopg

canonical = importlib.import_module("canonical")
DSN = os.environ["TIMESCALE_DSN"]


class CanonicalTelemetryTests(unittest.TestCase):
    def setUp(self):
        suffix = uuid.uuid4().hex
        self.source = "CI-CANON-" + suffix
        self.device = "device-" + suffix
        self.breaker = "breaker-" + suffix
        self.binding = "binding-" + suffix
        self.t0 = datetime.now(timezone.utc).replace(microsecond=0)

    def tearDown(self):
        with psycopg.connect(DSN) as db:
            db.execute(
                "DELETE FROM telemetry_current_state WHERE source_identity = %s",
                (self.source,),
            )
            db.execute(
                "DELETE FROM telemetry_energy_events WHERE energy_identity_id = %s",
                (self.breaker,),
            )
            db.execute(
                "DELETE FROM telemetry_energy_state WHERE energy_identity_id = %s",
                (self.breaker,),
            )
            db.execute(
                "DELETE FROM telemetry_entity_samples WHERE source_identity = %s",
                (self.source,),
            )
            db.execute(
                "DELETE FROM telemetry_samples WHERE source_identity = %s",
                (self.source,),
            )

    def payload(self, at, message_id, voltage=50.0, current=10.0, gap=120):
        iso = at.isoformat()
        return {
            "maxIntegrationGapSeconds": gap,
            "entitySample": {
                "bindingId": self.binding,
                "targetId": self.device,
                "targetType": "DEVICE",
                "entityId": self.device,
                "entityKind": "DEVICE",
                "sourceIdentity": self.source,
                "receivedAt": iso,
                "protocol": "BFDB",
                "messageId": message_id,
                "reported": {},
                "breakerReadings": [{
                    "deviceId": self.device,
                    "sourceIdentity": self.source,
                    "shelfId": "shelf-1",
                    "frameId": "frame-1",
                    "panelId": "panel-1",
                    "panelLabel": "A3",
                    "breakerId": self.breaker,
                    "breakerLabel": "01",
                    "rawPointId": "0_1_1",
                    "modbusPointId": "0_1_1",
                    "position": 1,
                    "receivedAt": iso,
                    "metrics": {
                        "voltageV": {
                            "value": voltage,
                            "observedAt": iso,
                            "origin": "SOURCE",
                            "quality": "GOOD",
                        },
                        "currentA": {
                            "value": current,
                            "observedAt": iso,
                            "origin": "SOURCE",
                            "quality": "GOOD",
                        },
                    },
                }],
            },
        }

    def state(self):
        with psycopg.connect(DSN) as db:
            return db.execute(
                """SELECT baseline_status, energy_lifetime_kwh, pending_energy_kwh,
                    covered_seconds, integrated_intervals, gap_intervals,
                    last_integration_at, last_power_w
                   FROM telemetry_energy_state
                   WHERE energy_identity_id = %s""",
                (self.breaker,),
            ).fetchone()

    def test_first_anchor_normal_interval_and_exact_retry(self):
        first = canonical.project_canonical_sample(
            DSN, self.payload(self.t0, "m1")
        )
        energy = first["sample"]["breakerReadings"][0]["metrics"]["energyKwh"]["value"]
        self.assertEqual(energy, 0.0)

        t1 = self.t0 + timedelta(seconds=60)
        second = canonical.project_canonical_sample(
            DSN, self.payload(t1, "m2")
        )
        expected = 500.0 * 60.0 / 3_600_000.0
        actual = second["sample"]["breakerReadings"][0]["metrics"]["energyKwh"]["value"]
        self.assertAlmostEqual(actual, expected, places=12)

        retry = canonical.project_canonical_sample(
            DSN, self.payload(t1, "m2")
        )
        retry_energy = retry["sample"]["breakerReadings"][0]["metrics"]["energyKwh"]["value"]
        self.assertAlmostEqual(retry_energy, expected, places=12)

        state = self.state()
        self.assertEqual(state[0], "CERTIFIED")
        self.assertAlmostEqual(float(state[1]), expected, places=12)
        self.assertEqual(int(state[4]), 1)
        with psycopg.connect(DSN) as db:
            events = db.execute(
                "SELECT count(*) FROM telemetry_energy_events WHERE energy_identity_id = %s",
                (self.breaker,),
            ).fetchone()[0]
        self.assertEqual(events, 2)

    def test_conflicting_replay_fails_without_mutating_lifetime(self):
        canonical.project_canonical_sample(DSN, self.payload(self.t0, "same"))
        before = self.state()
        with self.assertRaises(canonical.CanonicalConflict):
            canonical.project_canonical_sample(
                DSN, self.payload(self.t0, "same", current=11.0)
            )
        after = self.state()
        self.assertEqual(before[1:], after[1:])

    def test_out_of_order_and_large_gap_do_not_invent_consumption(self):
        canonical.project_canonical_sample(DSN, self.payload(self.t0, "m1"))
        t1 = self.t0 + timedelta(seconds=60)
        canonical.project_canonical_sample(DSN, self.payload(t1, "m2"))
        baseline = float(self.state()[1])

        canonical.project_canonical_sample(
            DSN, self.payload(self.t0 + timedelta(seconds=30), "m-out")
        )
        self.assertAlmostEqual(float(self.state()[1]), baseline, places=12)

        canonical.project_canonical_sample(
            DSN, self.payload(self.t0 + timedelta(seconds=600), "m-gap")
        )
        state = self.state()
        self.assertAlmostEqual(float(state[1]), baseline, places=12)
        self.assertEqual(int(state[5]), 1)
        self.assertEqual(state[6], self.t0 + timedelta(seconds=600))

    def test_p2_current_state_survives_without_history_scan(self):
        at = self.t0
        projected = canonical.project_canonical_sample(DSN, self.payload(at, "m1"))
        rows = canonical.query_current_samples(DSN, [self.device], "DEVICE")
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["messageId"], "m1")
        self.assertEqual(rows[0]["receivedAt"], at.isoformat())
        self.assertEqual(
            rows[0]["breakerReadings"][0]["metrics"]["energyKwh"]["value"],
            projected["sample"]["breakerReadings"][0]["metrics"]["energyKwh"]["value"],
        )

    def test_legacy_numeric_energy_without_provenance_requires_reconciliation(self):
        with psycopg.connect(DSN) as db:
            db.execute(
                """INSERT INTO telemetry_samples (
                     observed_at, received_at, source_identity, device_id, shelf_id,
                     frame_id, panel_id, breaker_id, raw_point_id, message_id,
                     voltage_v, current_a, power_w, energy_kwh
                   ) VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)""",
                (
                    self.t0, self.t0, self.source, self.device, "shelf-1",
                    "frame-1", "panel-1", self.breaker, "0_1_1", "legacy",
                    50.0, 10.0, 500.0, 99.0,
                ),
            )

        result = canonical.project_canonical_sample(
            DSN, self.payload(self.t0 + timedelta(seconds=60), "m1")
        )
        metrics = result["sample"]["breakerReadings"][0]["metrics"]
        self.assertNotIn("energyKwh", metrics)
        state = self.state()
        self.assertEqual(state[0], "RECONCILIATION_REQUIRED")
        self.assertIsNone(state[1])


if __name__ == "__main__":
    unittest.main(verbosity=2)
