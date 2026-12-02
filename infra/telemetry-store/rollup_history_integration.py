"""Disposable PostgreSQL integration for P3/P4.

Certifies UTC boundary splitting, weighted merge algebra, immutable FROZEN
rollups and canonical query routing. Never run against production.
"""

import importlib
import os
import uuid
import unittest
from datetime import datetime, timezone, timedelta

import psycopg

canonical = importlib.import_module("canonical")
rollups = importlib.import_module("rollups")
history = importlib.import_module("history_router")
DSN = os.environ["TIMESCALE_DSN"]


class RollupHistoryTests(unittest.TestCase):
    def setUp(self):
        suffix = uuid.uuid4().hex
        self.source = "CI-ROLLUP-" + suffix
        self.device = "device-" + suffix
        self.breaker = "breaker-" + suffix
        self.binding = "binding-" + suffix
        now = datetime.now(timezone.utc)
        # Use a closed historical day, never the current incomplete hour.
        self.day = (now - timedelta(days=3)).replace(
            hour=0, minute=0, second=0, microsecond=0
        )

    def tearDown(self):
        with psycopg.connect(DSN) as db:
            for table in (
                "telemetry_rollup_monthly",
                "telemetry_rollup_daily",
                "telemetry_rollup_hourly",
            ):
                db.execute(
                    f"DELETE FROM {table} WHERE energy_identity_id = %s",
                    (self.breaker,),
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
                "DELETE FROM telemetry_current_state WHERE source_identity = %s",
                (self.source,),
            )
            db.execute(
                "DELETE FROM telemetry_entity_samples WHERE source_identity = %s",
                (self.source,),
            )
            db.execute(
                "DELETE FROM telemetry_samples WHERE source_identity = %s",
                (self.source,),
            )
            # Coverage is global and may be shared by other isolated tests.
            # Delete only bucket rows inside this test's historical day.
            db.execute(
                """DELETE FROM telemetry_history_coverage
                   WHERE dataset='telemetry'
                     AND range_start >= %s AND range_start < %s""",
                (self.day, self.day + timedelta(days=2)),
            )

    def payload(self, at, message_id, current=20.0, voltage=50.0, gap=3600):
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
                    "panelId": "panel-A3",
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

    def project(self, at, message_id, current=20.0, voltage=50.0, gap=3600):
        return canonical.project_canonical_sample(
            DSN, self.payload(at, message_id, current, voltage, gap)
        )

    def test_cross_hour_energy_is_split_and_reconciles(self):
        t0 = self.day + timedelta(hours=10, minutes=59, seconds=30)
        t1 = self.day + timedelta(hours=11, seconds=30)
        self.project(t0, "m1", current=20.0)  # 1000 W anchor
        self.project(t1, "m2", current=20.0)

        result = rollups.materialize_hourly(
            DSN,
            self.day + timedelta(hours=10),
            self.day + timedelta(hours=12),
        )
        self.assertEqual(result["rows"], 2)

        with psycopg.connect(DSN) as db:
            rows = db.execute(
                """SELECT bucket_start, energy_stats
                   FROM telemetry_rollup_hourly
                   WHERE energy_identity_id = %s
                   ORDER BY bucket_start""",
                (self.breaker,),
            ).fetchall()

        self.assertEqual(len(rows), 2)
        expected_piece = 1000.0 * 30.0 / 3_600_000.0
        self.assertAlmostEqual(
            float(rows[0][1]["energyDeltaKwh"]), expected_piece, places=12
        )
        self.assertAlmostEqual(
            float(rows[1][1]["energyDeltaKwh"]), expected_piece, places=12
        )
        self.assertAlmostEqual(
            sum(float(row[1]["energyDeltaKwh"]) for row in rows),
            1000.0 * 60.0 / 3_600_000.0,
            places=12,
        )
        self.assertEqual(float(rows[0][1]["coveredSeconds"]), 30.0)
        self.assertEqual(float(rows[1][1]["coveredSeconds"]), 30.0)

    def test_daily_average_is_weighted_by_counts_not_average_of_averages(self):
        points = [
            (self.day + timedelta(hours=10, minutes=0), "a", 10.0),
            (self.day + timedelta(hours=11, minutes=0), "b", 20.0),
            (self.day + timedelta(hours=11, minutes=10), "c", 20.0),
            (self.day + timedelta(hours=11, minutes=20), "d", 20.0),
        ]
        for at, message_id, current in points:
            self.project(at, message_id, current=current)

        rollups.materialize_hourly(
            DSN,
            self.day + timedelta(hours=10),
            self.day + timedelta(hours=12),
        )
        rollups.advance_lifecycle(
            DSN,
            "HOURLY",
            self.day + timedelta(hours=10),
            self.day + timedelta(hours=12),
            "FINALIZED",
        )
        rollups.materialize_coarse(
            DSN, "DAILY", self.day, self.day + timedelta(days=1)
        )

        with psycopg.connect(DSN) as db:
            row = db.execute(
                """SELECT current_stats
                   FROM telemetry_rollup_daily
                   WHERE energy_identity_id = %s""",
                (self.breaker,),
            ).fetchone()
        self.assertIsNotNone(row)
        stats = row[0]
        self.assertEqual(int(stats["validCount"]), 4)
        self.assertAlmostEqual(float(stats["avgValue"]), 17.5, places=12)
        self.assertNotAlmostEqual(float(stats["avgValue"]), 15.0, places=12)

    def test_lifecycle_cannot_skip_and_frozen_bucket_is_immutable(self):
        t0 = self.day + timedelta(hours=8)
        t1 = t0 + timedelta(minutes=10)
        self.project(t0, "m1", current=5.0)
        self.project(t1, "m2", current=6.0)
        rollups.materialize_hourly(DSN, t0, t0 + timedelta(hours=1))

        with self.assertRaises(ValueError):
            rollups.advance_lifecycle(
                DSN, "HOURLY", t0, t0 + timedelta(hours=1), "FROZEN"
            )

        for target in ("FINALIZED", "VERIFIED", "FROZEN"):
            rollups.advance_lifecycle(
                DSN, "HOURLY", t0, t0 + timedelta(hours=1), target
            )

        with psycopg.connect(DSN) as db:
            before = db.execute(
                """SELECT revision, current_stats, energy_stats
                   FROM telemetry_rollup_hourly
                   WHERE energy_identity_id = %s""",
                (self.breaker,),
            ).fetchone()

        # New raw evidence inside the old hour cannot silently rewrite FROZEN.
        self.project(t0 + timedelta(minutes=20), "late", current=100.0)
        rollups.materialize_hourly(DSN, t0, t0 + timedelta(hours=1))

        with psycopg.connect(DSN) as db:
            after = db.execute(
                """SELECT revision, current_stats, energy_stats
                   FROM telemetry_rollup_hourly
                   WHERE energy_identity_id = %s""",
                (self.breaker,),
            ).fetchone()
        self.assertEqual(before, after)

    def test_p4_reads_frozen_hourly_and_declares_real_resolution(self):
        t0 = self.day + timedelta(hours=6)
        t1 = t0 + timedelta(minutes=10)
        self.project(t0, "m1", current=10.0)
        self.project(t1, "m2", current=12.0)
        rollups.materialize_hourly(DSN, t0, t0 + timedelta(hours=1))
        for target in ("FINALIZED", "VERIFIED", "FROZEN"):
            rollups.advance_lifecycle(
                DSN, "HOURLY", t0, t0 + timedelta(hours=1), target
            )

        response = history.query_history(
            DSN,
            self.breaker,
            t0,
            t0 + timedelta(hours=1),
            requested="HOURLY",
            point_budget=1000,
        )
        self.assertEqual(response["effectiveResolution"], "1h")
        self.assertEqual(response["tiersUsed"], ["HOURLY"])
        self.assertEqual(len(response["points"]), 1)
        self.assertEqual(response["points"][0]["sourceTier"], "HOURLY")
        self.assertIn("energyDeltaKwh", response["points"][0]["energy"])

    def test_legacy_chart_adapter_uses_weighted_stats_and_interval_energy(self):
        t0 = self.day + timedelta(hours=5)
        t1 = t0 + timedelta(minutes=10)
        self.project(t0, "compat-1", current=10.0, voltage=50.0)
        self.project(t1, "compat-2", current=12.0, voltage=50.0)

        rollups.materialize_hourly(DSN, t0, t0 + timedelta(hours=1))
        for target in ("FINALIZED", "VERIFIED", "FROZEN"):
            rollups.advance_lifecycle(
                DSN, "HOURLY", t0, t0 + timedelta(hours=1), target
            )

        points = history.query_history_legacy_aggregate(
            DSN,
            [self.breaker],
            t0,
            t0 + timedelta(hours=1),
            requested="HOURLY",
            point_budget=1000,
        )
        self.assertEqual(len(points), 1)
        self.assertEqual(points[0]["activeBreakers"], 1)
        self.assertAlmostEqual(points[0]["voltageV"], 50.0, places=12)
        self.assertAlmostEqual(points[0]["currentA"], 11.0, places=12)
        self.assertAlmostEqual(points[0]["powerW"], 550.0, places=12)
        expected_energy = ((500.0 + 600.0) / 2.0) * 600.0 / 3_600_000.0
        self.assertAlmostEqual(points[0]["energyKwh"], expected_energy, places=12)


if __name__ == "__main__":
    unittest.main(verbosity=2)
