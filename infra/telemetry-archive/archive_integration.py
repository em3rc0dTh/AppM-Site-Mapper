"""Disposable P7 archive integration tests.

Uses an isolated Timescale test DB and temporary filesystem namespaces.
"""

import importlib
import os
import tempfile
import types
import uuid
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

import psycopg
from psycopg.types.json import Jsonb

archive = importlib.import_module("archive")
DSN = os.environ["TIMESCALE_DSN"]


class ArchiveTests(unittest.TestCase):
    def setUp(self):
        self.suffix = uuid.uuid4().hex
        self.source = "CI-ARCH-" + self.suffix
        self.breaker = "breaker-" + self.suffix
        self.device = "device-" + self.suffix
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.archive_root = self.root / "archive"
        self.operational_root = self.root / "operational"
        self.archive_root.mkdir()
        self.operational_root.mkdir()
        os.environ["ARCHIVE_ROOT"] = str(self.archive_root)
        os.environ["OPERATIONAL_STORAGE_PATH"] = str(self.operational_root)
        self.archive_id = None
        self.run_id = uuid.uuid4()

        self.sample_at = (
            datetime.now(timezone.utc) - timedelta(days=40)
        ).replace(minute=5, second=0, microsecond=0)

        with psycopg.connect(DSN) as db:
            db.execute(
                """INSERT INTO telemetry_samples (
                     observed_at, received_at, source_identity, device_id,
                     shelf_id, frame_id, panel_id, breaker_id, raw_point_id,
                     message_id, state, voltage_v, current_a, power_w, energy_kwh,
                     raw_current_a, current_calibration_factor,
                     current_calibration_version
                   ) VALUES (
                     %s,%s,%s,%s,'shelf-1','frame-1','panel-A3',%s,'0_1_1',
                     %s,'ONLINE',50,10,500,1.25,10,1.0,'CAL-CI'
                   )""",
                (
                    self.sample_at,
                    self.sample_at,
                    self.source,
                    self.device,
                    self.breaker,
                    "msg-" + self.suffix,
                ),
            )
            chunk = db.execute(
                """SELECT range_start, range_end
                   FROM timescaledb_information.chunks
                   WHERE hypertable_schema='public'
                     AND hypertable_name='telemetry_samples'
                     AND range_start <= %s AND range_end > %s
                   ORDER BY range_start
                   LIMIT 1""",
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
                     %s,%s,'{}'::jsonb,NOW(),NOW()
                   )""",
                (
                    self.run_id,
                    self.end + timedelta(days=1),
                    Jsonb(
                        {
                            "sourceCapture": {
                                "earliestExpiresAt": (
                                    datetime.now(timezone.utc) + timedelta(days=30)
                                ).isoformat()
                            }
                        }
                    ),
                ),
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

    def tearDown(self):
        with psycopg.connect(DSN) as db:
            if self.archive_id:
                db.execute(
                    "DELETE FROM telemetry_archive_restore_runs WHERE archive_id=%s",
                    (self.archive_id,),
                )
                db.execute(
                    "DELETE FROM telemetry_archive_objects WHERE archive_id=%s",
                    (self.archive_id,),
                )
                db.execute(
                    "DELETE FROM telemetry_archive_catalog WHERE archive_id=%s",
                    (self.archive_id,),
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
                "DELETE FROM telemetry_samples WHERE source_identity=%s",
                (self.source,),
            )
        self.tmp.cleanup()

    def export_args(self, policy="OPTIONAL"):
        return types.SimpleNamespace(
            dataset="telemetry_samples",
            source_class="CANONICAL_RAW",
            from_time=self.start.isoformat(),
            to_time=self.end.isoformat(),
            policy=policy,
            batch_size=100,
            max_rows_per_object=1000,
            l5_certified=True,
        )

    def test_optional_archive_commits_verifies_and_rehydrates_without_live_mutation(self):
        with psycopg.connect(DSN) as db:
            raw_before = db.execute(
                "SELECT count(*) FROM telemetry_samples WHERE source_identity=%s",
                (self.source,),
            ).fetchone()[0]
            p1_before = db.execute(
                "SELECT count(*) FROM telemetry_energy_state"
            ).fetchone()[0]
            p2_before = db.execute(
                "SELECT count(*) FROM telemetry_current_state"
            ).fetchone()[0]

        result = archive.export_archive(self.export_args())
        self.archive_id = uuid.UUID(result["archiveId"])
        self.assertEqual(result["state"], "COMMITTED")
        self.assertGreaterEqual(result["rowCount"], 1)

        verify = archive.verify_archive(
            types.SimpleNamespace(archive_id=str(self.archive_id))
        )
        self.assertTrue(verify["objectChecksums"])
        self.assertTrue(verify["rowCounts"])

        rehydrated_root = self.root / "rehydrated"
        receipt = archive.isolated_rehydrate(
            types.SimpleNamespace(
                archive_id=str(self.archive_id),
                output_root=str(rehydrated_root),
                requested_by="ci",
            )
        )
        self.assertFalse(receipt["activeRawModified"])
        self.assertFalse(receipt["p1Modified"])
        self.assertFalse(receipt["p2Modified"])
        self.assertFalse(receipt["livePublished"])

        with psycopg.connect(DSN) as db:
            raw_after = db.execute(
                "SELECT count(*) FROM telemetry_samples WHERE source_identity=%s",
                (self.source,),
            ).fetchone()[0]
            p1_after = db.execute(
                "SELECT count(*) FROM telemetry_energy_state"
            ).fetchone()[0]
            p2_after = db.execute(
                "SELECT count(*) FROM telemetry_current_state"
            ).fetchone()[0]
            state = db.execute(
                "SELECT state FROM telemetry_archive_catalog WHERE archive_id=%s",
                (self.archive_id,),
            ).fetchone()[0]
        self.assertEqual(state, "COMMITTED")
        self.assertEqual(raw_before, raw_after)
        self.assertEqual(p1_before, p1_after)
        self.assertEqual(p2_before, p2_after)

    def test_checksum_tamper_is_detected_after_commit(self):
        result = archive.export_archive(self.export_args())
        self.archive_id = uuid.UUID(result["archiveId"])

        backend = archive.FilesystemBackend.from_environment()
        with psycopg.connect(DSN) as db:
            manifest_locator = db.execute(
                """SELECT manifest_locator
                   FROM telemetry_archive_catalog
                   WHERE archive_id=%s""",
                (self.archive_id,),
            ).fetchone()[0]
        manifest = __import__("json").loads(
            (backend.root / manifest_locator).read_bytes()
        )
        object_path = backend.root / manifest["objects"][0]["locator"]
        with open(object_path, "ab") as handle:
            handle.write(b"tamper")

        with self.assertRaises(archive.ArchiveChecksumError):
            archive.verify_archive(
                types.SimpleNamespace(archive_id=str(self.archive_id))
            )

    def test_required_archive_rejects_same_physical_device(self):
        # Both paths are intentionally inside the same temp filesystem.
        with self.assertRaises(archive.ArchiveBackendError):
            archive.export_archive(self.export_args(policy="REQUIRED"))


if __name__ == "__main__":
    unittest.main(verbosity=2)
