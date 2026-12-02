"""P10 capacity model integration tests against disposable PostgreSQL."""

import importlib
import os
import uuid
import unittest
from datetime import datetime, timedelta, timezone

import psycopg
from psycopg.types.json import Jsonb

capacity = importlib.import_module("capacity")
DSN = os.environ["TIMESCALE_DSN"]


def snapshot(at, total, used, permanent=1_000_000_000, protected=500_000_000, mongo=2_000_000_000):
    tables = {}
    for name in capacity.RAW_DATASETS:
        tables[name] = {"totalBytes": 1_000_000_000}
    for name in capacity.PERMANENT_DATASETS:
        tables[name] = {"totalBytes": permanent // len(capacity.PERMANENT_DATASETS)}
    for name in capacity.PROTECTED_DATASETS:
        tables[name] = {"totalBytes": protected}
    return {
        "capturedAt": at.isoformat(),
        "filesystem": {
            "path": "/timescale-data",
            "totalBytes": total,
            "freeBytes": total - used,
            "availableBytes": total - used,
            "usedBytes": used,
        },
        "postgres": {
            "databaseBytes": 3_000_000_000,
            "walLsn": "0/1",
            "tempBytesCumulative": 0,
            "blockReadMsCumulative": 0,
            "blockWriteMsCumulative": 0,
            "statsReset": None,
            "timescaleVersion": "2.32.2",
            "tables": tables,
            "rawChunkDistribution": {
                "count": 2,
                "minBytes": 100_000_000,
                "medianBytes": 150_000_000,
                "p95Bytes": 200_000_000,
                "maxBytes": 200_000_000,
            },
        },
        "mongo": {
            "dataBytes": mongo,
            "storageBytes": mongo,
            "indexBytes": 0,
            "totalBytes": mongo,
            "collections": {},
        },
    }


class CapacityTests(unittest.TestCase):
    def setUp(self):
        self.domain = "ci-cap-" + uuid.uuid4().hex
        self.profile_id = None
        self.measurement_ids = []

    def tearDown(self):
        with psycopg.connect(DSN) as db:
            db.execute(
                "DELETE FROM telemetry_capacity_observations WHERE storage_domain=%s",
                (self.domain,),
            )
            db.execute(
                "DELETE FROM telemetry_guardian_authorizations WHERE storage_domain=%s",
                (self.domain,),
            )
            db.execute(
                "DELETE FROM telemetry_capacity_profiles WHERE storage_domain=%s",
                (self.domain,),
            )
            db.execute(
                "DELETE FROM telemetry_capacity_measurement_runs WHERE storage_domain=%s",
                (self.domain,),
            )

    def insert_measurement(self, klass, duration, raw_day, permanent_day, mongo_day, fs_sec, wal_hour):
        run_id = uuid.uuid4()
        self.measurement_ids.append(run_id)
        end = datetime.now(timezone.utc)
        start = end - timedelta(seconds=duration)
        total = 1_000_000_000_000
        start_snapshot = snapshot(start, total, 50_000_000_000)
        end_snapshot = snapshot(end, total, 55_000_000_000)
        derived = {
            "durationSeconds": float(duration),
            "rawBytesPerDay": float(raw_day),
            "permanentBytesPerDay": float(permanent_day),
            "mongoBytesPerDay": float(mongo_day),
            "filesystemBytesPerSecond": float(fs_sec),
            "walBytesPerHour": float(wal_hour),
        }
        with psycopg.connect(DSN) as db:
            db.execute(
                """INSERT INTO telemetry_capacity_measurement_runs (
                     measurement_run_id, storage_domain, measurement_class,
                     status, source_profile, start_snapshot, end_snapshot,
                     derived, started_at, completed_at
                   ) VALUES (
                     %s,%s,%s,'COMPLETED',%s,%s,%s,%s,%s,%s
                   )""",
                (
                    run_id,
                    self.domain,
                    klass,
                    Jsonb({"qdfs": 3, "circuitsPerQdf": 96, "cadenceSeconds": 300}),
                    Jsonb(start_snapshot),
                    Jsonb(end_snapshot),
                    Jsonb(derived),
                    start,
                    end,
                ),
            )

    def build(self):
        self.insert_measurement("STEADY", 86400, 120_000_000, 2_000_000, 10_000_000, 2000, 8_000_000)
        self.insert_measurement("EXTENDED", 7 * 86400, 130_000_000, 2_200_000, 11_000_000, 2200, 9_000_000)
        self.insert_measurement("BURST", 3600, 180_000_000, 3_000_000, 15_000_000, 5000, 20_000_000)
        reserves = {
            "osDockerBytes": 20_000_000_000,
            "pgMaintenanceBytes": 10_000_000_000,
            "guardianBytes": 2_000_000_000,
            "archiveStageBytes": 0,
            "migrationBytes": 20_000_000_000,
            "safetyBytes": 10_000_000_000,
            "hysteresisBytes": 20_000_000_000,
            "walReserveHours": 6,
            "reactionSeconds": 300,
            "criticalReactionSeconds": 120,
            "burstMultiplier": 2,
            "maxChunksPerCycle": 4,
            "maxReclaimBytesPerCycle": 50_000_000_000,
            "checkIntervalSeconds": 60,
            "allowEmergencyRawWindowBreach": False,
            "driftToleranceMultiplier": 1.5,
            "driftWindowSeconds": 3600,
            "driftObservationIntervalSeconds": 900,
        }
        result = capacity.build_profile(
            DSN,
            self.domain,
            permanent_history_horizon_years=10,
            minimum_raw_days=30,
            source_capture_retention_days=90,
            safety_factor=1.5,
            reserves=reserves,
        )
        self.profile_id = uuid.UUID(result["capacityProfileId"])
        return result

    def test_profile_derives_thresholds_and_requires_explicit_approval(self):
        result = self.build()
        self.assertTrue(result["capacityFeasible"])
        thresholds = result["thresholds"]
        self.assertLess(thresholds["lowWaterPercent"], thresholds["highWaterPercent"])
        self.assertLess(
            thresholds["highWaterPercent"], thresholds["emergencyWaterPercent"]
        )
        self.assertGreater(
            thresholds["targetFreeBytes"], thresholds["minFreeBytes"]
        )
        self.assertGreater(
            thresholds["minFreeBytes"], thresholds["emergencyMinFreeBytes"]
        )

        approved = capacity.approve_profile(
            DSN,
            self.profile_id,
            approved_by="ci",
            approval_ref="P10-CI",
        )
        self.assertEqual(approved["status"], "APPROVED")

    def test_drift_marks_approved_profile_invalid_for_guardian(self):
        result = self.build()
        capacity.approve_profile(
            DSN,
            self.profile_id,
            approved_by="ci",
            approval_ref="P10-CI",
        )
        assumptions = result["assumptions"]
        previous_at = datetime.now(timezone.utc) - timedelta(
            seconds=assumptions["driftWindowSeconds"] + 10
        )
        previous = snapshot(previous_at, 1_000_000_000_000, 100_000_000_000)
        with psycopg.connect(DSN) as db:
            db.execute(
                """INSERT INTO telemetry_capacity_observations (
                     observation_id, storage_domain, capacity_profile_id,
                     snapshot, observed_at
                   ) VALUES (%s,%s,%s,%s,%s)""",
                (
                    uuid.uuid4(),
                    self.domain,
                    self.profile_id,
                    Jsonb(previous),
                    previous_at,
                ),
            )

        original = capacity.capture_snapshot
        try:
            now = datetime.now(timezone.utc)
            # Deliberately huge growth over one drift window.
            capacity.capture_snapshot = lambda dsn, path: snapshot(
                now, 1_000_000_000_000, 300_000_000_000
            )
            drift = capacity.observe_drift(
                DSN, "/unused", self.domain
            )
        finally:
            capacity.capture_snapshot = original

        self.assertEqual(drift["status"], "DRIFTED")
        with psycopg.connect(DSN) as db:
            status = db.execute(
                """SELECT status FROM telemetry_capacity_profiles
                   WHERE capacity_profile_id=%s""",
                (self.profile_id,),
            ).fetchone()[0]
        self.assertEqual(status, "DRIFTED")


if __name__ == "__main__":
    unittest.main(verbosity=2)
