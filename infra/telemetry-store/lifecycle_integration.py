"""Disposable P8 lifecycle integration tests."""

import importlib
import os
import uuid
import unittest
from datetime import datetime, timedelta, timezone

import psycopg
from psycopg.types.json import Jsonb

lifecycle = importlib.import_module("lifecycle")
DSN = os.environ["TIMESCALE_DSN"]


def metric(value):
    return {
        "firstValue": value,
        "firstAt": None,
        "lastValue": value,
        "lastAt": None,
        "minValue": value,
        "maxValue": value,
        "sumValue": value,
        "sumSquares": value * value,
        "validCount": 1,
        "metricPresentCount": 1,
        "qualityCounts": {"GOOD": 1},
        "avgValue": value,
        "stddev": 0.0,
    }


class LifecycleTests(unittest.TestCase):
    def setUp(self):
        suffix = uuid.uuid4().hex
        self.source = "CI-P8-" + suffix
        self.breaker = "breaker-" + suffix
        self.device = "device-" + suffix
        self.run_id = uuid.uuid4()
        self.storage_domain = "ci-p8-" + suffix
        self.sample_at = (
            datetime.now(timezone.utc) - timedelta(days=50)
        ).replace(minute=5, second=0, microsecond=0)

        with psycopg.connect(DSN) as db:
            db.execute(
                """INSERT INTO telemetry_samples (
                     observed_at, received_at, source_identity, device_id,
                     shelf_id, frame_id, panel_id, breaker_id, raw_point_id,
                     message_id, voltage_v, current_a, power_w, energy_kwh
                   ) VALUES (
                     %s,%s,%s,%s,'shelf-1','frame-1','panel-A3',%s,'0_1_1',
                     %s,50,10,500,1.0
                   )""",
                (
                    self.sample_at,
                    self.sample_at,
                    self.source,
                    self.device,
                    self.breaker,
                    "p8-" + suffix,
                ),
            )
            chunk = db.execute(
                """SELECT range_start, range_end
                   FROM timescaledb_information.chunks
                   WHERE hypertable_schema='public'
                     AND hypertable_name='telemetry_samples'
                     AND range_start <= %s AND range_end > %s
                   ORDER BY range_start LIMIT 1""",
                (self.sample_at, self.sample_at),
            ).fetchone()
            self.assertIsNotNone(chunk)
            self.start, self.end = chunk

            db.execute(
                """INSERT INTO telemetry_migration_runs (
                     migration_run_id, migration_version, release_id,
                     mode, status, t0, source_inventory, report,
                     started_at, completed_at
                   ) VALUES (
                     %s,'ci','ci','RETENTION_ELIGIBLE','COMPLETED',
                     %s,'{}'::jsonb,'{}'::jsonb,NOW(),NOW()
                   )""",
                (self.run_id, self.end + timedelta(days=1)),
            )
            db.execute(
                """INSERT INTO telemetry_migration_ranges (
                     migration_run_id, dataset, range_start, range_end,
                     state, rows_scanned, rows_written
                   ) VALUES (
                     %s,'telemetry_hourly',%s,%s,'FROZEN',1,1
                   )""",
                (self.run_id, self.start, self.end),
            )

            hour = self.sample_at.replace(minute=0, second=0, microsecond=0)
            pkey = uuid.uuid4().hex
            db.execute(
                """INSERT INTO telemetry_rollup_hourly (
                     bucket_start, bucket_end, energy_identity_id, provenance_key,
                     source_identity, device_id, shelf_id, frame_id, panel_id,
                     raw_point_id, authority_version, epoch_id,
                     voltage_stats, current_stats, power_stats, energy_stats,
                     observation_count, quality_counts, lifecycle,
                     finalized_at, verified_at, frozen_at
                   ) VALUES (
                     %s,%s,%s,%s,%s,%s,'shelf-1','frame-1','panel-A3',
                     '0_1_1','SITE_MAPPER_VI_V1','EPOCH-0001',
                     %s,%s,%s,%s,1,'{}'::jsonb,'FROZEN',NOW(),NOW(),NOW()
                   )""",
                (
                    hour,
                    hour + timedelta(hours=1),
                    self.breaker,
                    pkey,
                    self.source,
                    self.device,
                    Jsonb(metric(50.0)),
                    Jsonb(metric(10.0)),
                    Jsonb(metric(500.0)),
                    Jsonb(
                        {
                            "lifetimeStartKwh": 0.9,
                            "lifetimeEndKwh": 1.0,
                            "energyDeltaKwh": 0.1,
                            "reconciliationAdjustmentKwh": 0.0,
                            "coveredSeconds": 720.0,
                            "integratedIntervals": 1,
                            "intervalPieces": 1,
                            "gapIntervals": 0,
                            "quality": "GOOD",
                        }
                    ),
                ),
            )
            db.execute(
                """INSERT INTO telemetry_history_coverage (
                     dataset, resolution, range_start, range_end,
                     lifecycle, metadata
                   ) VALUES (
                     'telemetry','HOURLY',%s,%s,'FROZEN','{}'::jsonb
                   )
                   ON CONFLICT (
                     dataset, resolution, range_start, range_end
                   ) DO UPDATE SET lifecycle='FROZEN'""",
                (self.start, self.end),
            )
            db.execute(
                """INSERT INTO telemetry_dataset_watermark (
                     dataset, resolution, available_from, available_to, metadata
                   ) VALUES (
                     'telemetry_samples','RAW',%s,%s,'{}'::jsonb
                   )
                   ON CONFLICT (dataset, resolution)
                   DO UPDATE SET available_from=EXCLUDED.available_from,
                     available_to=EXCLUDED.available_to""",
                (self.start, self.end),
            )

        self.lifecycle_id = None

    def tearDown(self):
        with psycopg.connect(DSN) as db:
            if self.lifecycle_id:
                db.execute(
                    "DELETE FROM telemetry_lifecycle_events WHERE lifecycle_range_id=%s",
                    (self.lifecycle_id,),
                )
                db.execute(
                    "DELETE FROM telemetry_lifecycle_ranges WHERE lifecycle_range_id=%s",
                    (self.lifecycle_id,),
                )
            db.execute(
                "DELETE FROM telemetry_lifecycle_safety WHERE storage_domain=%s",
                (self.storage_domain,),
            )
            db.execute(
                "DELETE FROM telemetry_migration_ranges WHERE migration_run_id=%s",
                (self.run_id,),
            )
            db.execute(
                "DELETE FROM telemetry_migration_runs WHERE migration_run_id=%s",
                (self.run_id,),
            )
            db.execute(
                "DELETE FROM telemetry_rollup_hourly WHERE energy_identity_id=%s",
                (self.breaker,),
            )
            db.execute(
                "DELETE FROM telemetry_samples WHERE source_identity=%s",
                (self.source,),
            )

    def freeze(self):
        result = lifecycle.freeze_range(
            DSN,
            "telemetry_samples",
            self.start,
            self.end,
            actor="ci",
        )
        self.lifecycle_id = uuid.UUID(result["lifecycleRangeId"])
        return result

    def test_pinned_timescale_version_and_retirement_readiness(self):
        with psycopg.connect(DSN) as db:
            version = db.execute(
                "SELECT extversion FROM pg_extension WHERE extname='timescaledb'"
            ).fetchone()[0]
        self.assertEqual(version, lifecycle.EXPECTED_TIMESCALE_VERSION)

        frozen = self.freeze()
        self.assertEqual(frozen["state"], "FROZEN")
        audit = lifecycle.audit_safety(DSN, self.storage_domain)
        self.assertEqual(audit["status"], "HEALTHY")

        ready = lifecycle.mark_retirement_ready(
            DSN,
            self.lifecycle_id,
            storage_domain=self.storage_domain,
            actor="ci",
        )
        self.assertEqual(ready["state"], "RAW_RETIREMENT_READY")

    def test_freeze_range_must_match_exact_physical_chunk(self):
        with self.assertRaises(lifecycle.LifecycleConflict):
            lifecycle.freeze_range(
                DSN,
                "telemetry_samples",
                self.start,
                self.end - timedelta(seconds=1),
            )

    def test_policy_fingerprint_drift_revokes_safety(self):
        self.freeze()
        lifecycle.audit_safety(DSN, self.storage_domain)
        with psycopg.connect(DSN) as db:
            db.execute(
                """UPDATE telemetry_lifecycle_ranges
                   SET policy_fingerprint='tampered'
                   WHERE lifecycle_range_id=%s""",
                (self.lifecycle_id,),
            )
        audit = lifecycle.audit_safety(DSN, self.storage_domain)
        self.assertEqual(audit["status"], "DEGRADED")
        self.assertTrue(
            any(
                item["code"] == "POLICY_FINGERPRINT_DRIFT"
                for item in audit["diagnostics"]["violations"]
            )
        )

    def test_restore_of_raw_marked_dropped_blocks_guardian(self):
        self.freeze()
        with psycopg.connect(DSN) as db:
            db.execute(
                """UPDATE telemetry_lifecycle_ranges
                   SET state='RAW_DROPPED', raw_dropped_at=NOW()
                   WHERE lifecycle_range_id=%s""",
                (self.lifecycle_id,),
            )
        audit = lifecycle.audit_safety(DSN, self.storage_domain)
        self.assertEqual(audit["status"], "BLOCKED")
        self.assertTrue(audit["diagnostics"]["violations"])


if __name__ == "__main__":
    unittest.main(verbosity=2)
