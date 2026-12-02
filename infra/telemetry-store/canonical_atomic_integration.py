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
                "DELETE FROM telemetry_current_state WHERE source_identity LIKE %s",
                (self.source + "%",),
            )
            db.execute(
                "DELETE FROM telemetry_energy_events WHERE energy_identity_id LIKE %s",
                (self.breaker + "%",),
            )
            db.execute(
                "DELETE FROM telemetry_energy_state WHERE energy_identity_id LIKE %s",
                (self.breaker + "%",),
            )
            db.execute(
                "DELETE FROM telemetry_entity_samples WHERE source_identity LIKE %s",
                (self.source + "%",),
            )
            db.execute(
                "DELETE FROM telemetry_samples WHERE source_identity LIKE %s",
                (self.source + "%",),
            )

    def payload(
        self,
        at,
        message_id,
        voltage=50.0,
        current=10.0,
        gap=120,
        *,
        source_identity=None,
        breaker_id=None,
        raw_point_id="0_1_1",
        calibration_version=None,
    ):
        iso = at.isoformat()
        source_identity = source_identity or self.source
        breaker_id = breaker_id or self.breaker
        current_metric = {
            "value": current,
            "observedAt": iso,
            "origin": "SOURCE",
            "quality": "GOOD",
        }
        if calibration_version is not None:
            current_metric["calibrationVersion"] = calibration_version
        return {
            "maxIntegrationGapSeconds": gap,
            "entitySample": {
                "bindingId": self.binding,
                "targetId": self.device,
                "targetType": "DEVICE",
                "entityId": self.device,
                "entityKind": "DEVICE",
                "sourceIdentity": source_identity,
                "receivedAt": iso,
                "protocol": "BFDB",
                "messageId": message_id,
                "reported": {},
                "breakerReadings": [{
                    "deviceId": self.device,
                    "sourceIdentity": source_identity,
                    "shelfId": "shelf-1",
                    "frameId": "frame-1",
                    "panelId": "panel-1",
                    "panelLabel": "A3",
                    "breakerId": breaker_id,
                    "breakerLabel": "01",
                    "rawPointId": raw_point_id,
                    "modbusPointId": raw_point_id,
                    "position": 1,
                    "receivedAt": iso,
                    "metrics": {
                        "voltageV": {
                            "value": voltage,
                            "observedAt": iso,
                            "origin": "SOURCE",
                            "quality": "GOOD",
                        },
                        "currentA": current_metric,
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

    def test_valid_zero_is_an_accepted_interval_not_a_gap(self):
        canonical.project_canonical_sample(
            DSN, self.payload(self.t0, "z1", current=0.0)
        )
        canonical.project_canonical_sample(
            DSN,
            self.payload(self.t0 + timedelta(seconds=60), "z2", current=0.0),
        )
        state = self.state()
        self.assertEqual(state[0], "CERTIFIED")
        self.assertEqual(float(state[1]), 0.0)
        self.assertEqual(int(state[4]), 1)
        self.assertEqual(int(state[5]), 0)
        with psycopg.connect(DSN) as db:
            disposition = db.execute(
                """SELECT disposition
                   FROM telemetry_energy_events
                   WHERE energy_identity_id=%s
                   ORDER BY integration_at DESC
                   LIMIT 1""",
                (self.breaker,),
            ).fetchone()[0]
        self.assertEqual(disposition, "VALID_ZERO")

    def test_source_replacement_breaks_interval_but_preserves_same_identity_lifetime(self):
        canonical.project_canonical_sample(DSN, self.payload(self.t0, "s1"))
        t1 = self.t0 + timedelta(seconds=60)
        canonical.project_canonical_sample(DSN, self.payload(t1, "s2"))
        baseline = float(self.state()[1])

        replacement_source = self.source + "-replacement"
        t2 = t1 + timedelta(seconds=60)
        canonical.project_canonical_sample(
            DSN,
            self.payload(
                t2,
                "s3",
                source_identity=replacement_source,
            ),
        )
        after_boundary = self.state()
        self.assertAlmostEqual(float(after_boundary[1]), baseline, places=12)
        with psycopg.connect(DSN) as db:
            row = db.execute(
                """SELECT source_identity, disposition
                   FROM telemetry_energy_events
                   WHERE energy_identity_id=%s
                   ORDER BY integration_at DESC
                   LIMIT 1""",
                (self.breaker,),
            ).fetchone()
        self.assertEqual(row[0], replacement_source)
        self.assertEqual(row[1], "SOURCE_BOUNDARY")

        t3 = t2 + timedelta(seconds=60)
        canonical.project_canonical_sample(
            DSN,
            self.payload(
                t3,
                "s4",
                source_identity=replacement_source,
            ),
        )
        self.assertGreater(float(self.state()[1]), baseline)

    def test_calibration_change_never_integrates_across_boundary(self):
        canonical.project_canonical_sample(
            DSN,
            self.payload(self.t0, "c1", calibration_version="CAL-001"),
        )
        t1 = self.t0 + timedelta(seconds=60)
        canonical.project_canonical_sample(
            DSN,
            self.payload(t1, "c2", calibration_version="CAL-001"),
        )
        baseline = float(self.state()[1])

        t2 = t1 + timedelta(seconds=60)
        canonical.project_canonical_sample(
            DSN,
            self.payload(t2, "c3", calibration_version="CAL-002"),
        )
        after_boundary = self.state()
        self.assertAlmostEqual(float(after_boundary[1]), baseline, places=12)
        with psycopg.connect(DSN) as db:
            disposition = db.execute(
                """SELECT disposition
                   FROM telemetry_energy_events
                   WHERE energy_identity_id=%s
                   ORDER BY integration_at DESC
                   LIMIT 1""",
                (self.breaker,),
            ).fetchone()[0]
        self.assertEqual(disposition, "CALIBRATION_BOUNDARY")

        t3 = t2 + timedelta(seconds=60)
        canonical.project_canonical_sample(
            DSN,
            self.payload(t3, "c4", calibration_version="CAL-002"),
        )
        self.assertGreater(float(self.state()[1]), baseline)

    def test_distinct_breaker_identity_never_inherits_lifetime_implicitly(self):
        canonical.project_canonical_sample(DSN, self.payload(self.t0, "i1"))
        canonical.project_canonical_sample(
            DSN,
            self.payload(self.t0 + timedelta(seconds=60), "i2"),
        )
        original_lifetime = float(self.state()[1])
        self.assertGreater(original_lifetime, 0.0)

        replacement = self.breaker + "-replacement"
        canonical.project_canonical_sample(
            DSN,
            self.payload(
                self.t0 + timedelta(seconds=120),
                "i3",
                breaker_id=replacement,
                raw_point_id="0_1_2",
            ),
        )
        with psycopg.connect(DSN) as db:
            new_state = db.execute(
                """SELECT baseline_status, energy_lifetime_kwh
                   FROM telemetry_energy_state
                   WHERE energy_identity_id=%s""",
                (replacement,),
            ).fetchone()
            old_state = db.execute(
                """SELECT energy_lifetime_kwh
                   FROM telemetry_energy_state
                   WHERE energy_identity_id=%s""",
                (self.breaker,),
            ).fetchone()
        self.assertEqual(new_state[0], "CERTIFIED")
        self.assertEqual(float(new_state[1]), 0.0)
        self.assertAlmostEqual(float(old_state[0]), original_lifetime, places=12)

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
