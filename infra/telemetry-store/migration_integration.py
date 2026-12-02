"""Disposable PostgreSQL integration for P5 migration.

No destructive operation exists in this suite.
"""

import importlib
import os
import uuid
import unittest
from datetime import datetime, timezone, timedelta

import psycopg
from psycopg.types.json import Jsonb

migration = importlib.import_module("migration")
DSN = os.environ["TIMESCALE_DSN"]


class MigrationTests(unittest.TestCase):
    def setUp(self):
        suffix = uuid.uuid4().hex
        self.source = "CI-MIG-" + suffix
        self.device = "device-" + suffix
        self.breaker = "breaker-" + suffix
        self.binding = "binding-" + suffix
        # Align T0 for tests that certify a complete pre-T0 UTC hour.
        self.t0 = (datetime.now(timezone.utc) - timedelta(days=2)).replace(
            minute=0, second=0, microsecond=0
        )
        self.run_id = None

    def tearDown(self):
        with psycopg.connect(DSN) as db:
            if self.run_id:
                db.execute(
                    "DELETE FROM telemetry_reconciliation_log WHERE migration_run_id = %s",
                    (self.run_id,),
                )
                db.execute(
                    "DELETE FROM telemetry_migration_ranges WHERE migration_run_id = %s",
                    (self.run_id,),
                )
                db.execute(
                    "DELETE FROM telemetry_migration_runs WHERE migration_run_id = %s",
                    (self.run_id,),
                )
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
            db.execute(
                """DELETE FROM telemetry_history_coverage
                   WHERE range_start >= %s AND range_start < %s""",
                (self.t0 - timedelta(days=1), self.t0 + timedelta(days=1)),
            )

    def seed_legacy(self):
        first = self.t0 - timedelta(seconds=120)
        baseline_at = self.t0 - timedelta(seconds=60)
        tail = self.t0 - timedelta(seconds=30)
        rows = [
            (first, first, "m1", 1000.0),
            (baseline_at, baseline_at, "m2", 1000.0),
            (tail, tail, "m3", 1000.0),
        ]
        with psycopg.connect(DSN) as db:
            for observed, received, message, power in rows:
                db.execute(
                    """INSERT INTO telemetry_samples (
                         observed_at, received_at, source_identity, device_id,
                         shelf_id, frame_id, panel_id, breaker_id, raw_point_id,
                         message_id, voltage_v, current_a, power_w, energy_kwh
                       ) VALUES (
                         %s,%s,%s,%s,%s,%s,%s,%s,%s,%s,50,20,%s,%s
                       )""",
                    (
                        observed,
                        received,
                        self.source,
                        self.device,
                        "shelf-1",
                        "frame-1",
                        "panel-A3",
                        self.breaker,
                        "0_1_1",
                        message,
                        power,
                        99.0,
                    ),
                )

            # Explicit DERIVED lifetime evidence exists at baseline_at only.
            sample = {
                "bindingId": self.binding,
                "targetId": self.breaker,
                "targetType": "EQUIPMENT",
                "entityId": self.breaker,
                "entityKind": "EQUIPMENT",
                "sourceIdentity": self.source,
                "receivedAt": baseline_at.isoformat(),
                "protocol": "BFDB",
                "messageId": "m2",
                "reported": {
                    "voltageV": {
                        "value": 50.0,
                        "unit": "V",
                        "observedAt": baseline_at.isoformat(),
                        "origin": "SOURCE",
                    },
                    "currentA": {
                        "value": 20.0,
                        "unit": "A",
                        "observedAt": baseline_at.isoformat(),
                        "origin": "SOURCE",
                    },
                    "powerW": {
                        "value": 1000.0,
                        "unit": "W",
                        "observedAt": baseline_at.isoformat(),
                        "origin": "DERIVED",
                        "formula": "DC_V_X_I",
                    },
                    "energyKwh": {
                        "value": 10.0,
                        "unit": "kWh",
                        "observedAt": baseline_at.isoformat(),
                        "origin": "DERIVED",
                        "formula": "TRAPEZOIDAL_DC_POWER",
                        "temporalScope": "SITE_MAPPER_ACCUMULATED",
                    },
                },
            }
            db.execute(
                """INSERT INTO telemetry_entity_samples (
                     target_id, target_type, source_identity, binding_id,
                     received_at, sample
                   ) VALUES (%s,'EQUIPMENT',%s,%s,%s,%s)""",
                (
                    self.breaker,
                    self.source,
                    self.binding,
                    baseline_at,
                    Jsonb(sample),
                ),
            )

    def start(self):
        result = migration.start_run(
            DSN,
            release_id="ci-p5",
            operator_identity="ci",
            t0=self.t0,
            source_capture_inventory={"policy": "OPTIONAL"},
        )
        self.run_id = result["migrationRunId"]
        return result

    def test_t0_tail_is_added_and_rerun_is_idempotent(self):
        self.seed_legacy()
        self.start()

        result = migration.seed_energy_baselines(DSN, self.run_id)
        self.assertEqual(result["certified"], 1)

        # Baseline 10 kWh at T0-60 plus one accepted 30s tail to T0.
        expected = 10.0 + 1000.0 * 30.0 / 3_600_000.0
        with psycopg.connect(DSN) as db:
            state = db.execute(
                """SELECT baseline_status, energy_lifetime_kwh
                   FROM telemetry_energy_state
                   WHERE energy_identity_id = %s""",
                (self.breaker,),
            ).fetchone()
        self.assertEqual(state[0], "CERTIFIED")
        self.assertAlmostEqual(float(state[1]), expected, places=12)

        # Repeating the seed does not duplicate reconciliation evidence.
        migration.seed_energy_baselines(DSN, self.run_id)
        with psycopg.connect(DSN) as db:
            count = db.execute(
                """SELECT count(*)
                   FROM telemetry_reconciliation_log
                   WHERE migration_run_id = %s
                     AND energy_identity_id = %s
                     AND classification = 'LEGACY_DERIVED_BASELINE'""",
                (self.run_id, self.breaker),
            ).fetchone()[0]
        self.assertEqual(count, 1)

    def test_interval_backfill_makes_hourly_energy_verifiable_without_raw_delete(self):
        self.seed_legacy()
        self.start()
        migration.seed_energy_baselines(DSN, self.run_id)
        rebuilt = migration.reconstruct_legacy_intervals(DSN, self.run_id, 120)
        self.assertEqual(rebuilt["resetRequired"], 0)
        self.assertGreaterEqual(rebuilt["eventsBackfilled"], 3)

        hour = (self.t0 - timedelta(hours=1)).replace(minute=0, second=0, microsecond=0)
        before_raw = None
        with psycopg.connect(DSN) as db:
            before_raw = db.execute(
                "SELECT count(*) FROM telemetry_samples WHERE source_identity = %s",
                (self.source,),
            ).fetchone()[0]

        result = migration.backfill_hourly(
            DSN,
            self.run_id,
            hour,
            self.t0,
            chunk_hours=1,
        )
        self.assertTrue(any(item["state"] == "VERIFIED" for item in result["ranges"]))

        with psycopg.connect(DSN) as db:
            after_raw = db.execute(
                "SELECT count(*) FROM telemetry_samples WHERE source_identity = %s",
                (self.source,),
            ).fetchone()[0]
            rollup = db.execute(
                """SELECT energy_stats
                   FROM telemetry_rollup_hourly
                   WHERE energy_identity_id = %s
                   ORDER BY bucket_start DESC LIMIT 1""",
                (self.breaker,),
            ).fetchone()
        self.assertEqual(before_raw, after_raw)
        self.assertIsNotNone(rollup)
        self.assertGreater(float(rollup[0]["energyDeltaKwh"]), 0.0)

    def test_current_seed_preserves_original_timestamp(self):
        self.seed_legacy()
        self.start()
        migration.seed_energy_baselines(DSN, self.run_id)
        result = migration.seed_current_state(DSN, self.run_id)
        self.assertEqual(result["seeded"], 1)

        with psycopg.connect(DSN) as db:
            row = db.execute(
                """SELECT received_at, sample
                   FROM telemetry_current_state
                   WHERE target_id = %s""",
                (self.breaker,),
            ).fetchone()
        self.assertEqual(row[0], self.t0 - timedelta(seconds=60))
        self.assertEqual(
            row[1]["receivedAt"],
            (self.t0 - timedelta(seconds=60)).isoformat(),
        )
        expected = 10.0 + 1000.0 * 30.0 / 3_600_000.0
        self.assertAlmostEqual(
            float(row[1]["reported"]["energyKwh"]["value"]),
            expected,
            places=12,
        )


if __name__ == "__main__":
    unittest.main(verbosity=2)
