"""Disposable destructive P6/P8 Golden Path integration.

This test intentionally drops one isolated historical Timescale chunk in CI.
Never run against production.
"""

import json
import os
import uuid
import unittest
from datetime import datetime, timedelta, timezone
from urllib.parse import urlencode
from urllib.request import Request, urlopen

import psycopg
from psycopg.types.json import Jsonb

import guardian

DSN = os.environ["TIMESCALE_DSN"]
STORE = os.environ["TELEMETRY_STORE_URL"].rstrip("/")
TOKEN = os.environ["TELEMETRY_STORE_TOKEN"]
DOMAIN = os.environ.get("GUARDIAN_STORAGE_DOMAIN", "timescale-primary")
STORAGE_PATH = os.environ["GUARDIAN_STORAGE_PATH"]


def post(path, payload):
    request = Request(
        STORE + path,
        data=json.dumps(payload).encode(),
        method="POST",
        headers={
            "authorization": "Bearer " + TOKEN,
            "content-type": "application/json",
        },
    )
    with urlopen(request, timeout=15) as response:
        body = json.loads(response.read().decode())
        if response.status >= 300:
            raise AssertionError((response.status, body))
        return body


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


class GuardianGoldenPathTests(unittest.TestCase):
    def setUp(self):
        suffix = uuid.uuid4().hex
        self.source = "CI-GUARD-" + suffix
        self.breaker = "breaker-" + suffix
        self.device = "device-" + suffix
        self.run_id = uuid.uuid4()
        self.profile_id = uuid.uuid4()
        self.auth_id = uuid.uuid4()
        self.lifecycle_id = None

        # Deliberately ancient so this test chunk sorts before all other CI chunks.
        self.sample_at = datetime(2000, 1, 3, 0, 5, tzinfo=timezone.utc)

        fs = guardian.filesystem_snapshot(STORAGE_PATH)
        total = int(fs["totalBytes"])
        used_pct = float(fs["usedPercent"])

        # Force HIGH without threatening the disposable filesystem.
        high = min(99.0, max(0.02, used_pct / 2 if used_pct > 0.02 else 0.02))
        low = max(0.0, high / 2)
        emergency = min(99.99, max(high + 0.5, 99.0))
        if not (low < high < emergency):
            low, high, emergency = 0.0, 0.01, 99.99

        with psycopg.connect(DSN) as db:
            # Keep all source rows inside one physical Timescale chunk.
            db.execute(
                """INSERT INTO telemetry_samples (
                     observed_at, received_at, source_identity, device_id,
                     shelf_id, frame_id, panel_id, breaker_id, raw_point_id,
                     message_id, state, voltage_v, current_a, power_w, energy_kwh
                   ) VALUES (
                     %s,%s,%s,%s,'shelf-ci','frame-ci','panel-ci',%s,'0_1_1',
                     %s,'ONLINE',50,10,500,1.0
                   )""",
                (
                    self.sample_at,
                    self.sample_at,
                    self.source,
                    self.device,
                    self.breaker,
                    "gold-" + suffix,
                ),
            )
            chunk = db.execute(
                """SELECT chunk_schema, chunk_name, range_start, range_end
                   FROM timescaledb_information.chunks
                   WHERE hypertable_schema='public'
                     AND hypertable_name='telemetry_samples'
                     AND range_start <= %s AND range_end > %s
                   ORDER BY range_start LIMIT 1""",
                (self.sample_at, self.sample_at),
            ).fetchone()
            self.assertIsNotNone(chunk)
            self.chunk_schema, self.chunk_name, self.start, self.end = chunk

            db.execute(
                """INSERT INTO telemetry_energy_state (
                     energy_identity_id, baseline_status, epoch_id,
                     authority_version, source_identity,
                     last_integration_at, last_observed_at, last_received_at,
                     last_power_w, energy_lifetime_kwh, pending_energy_kwh,
                     covered_seconds, integrated_intervals, gap_intervals,
                     quality, updated_at
                   ) VALUES (
                     %s,'CERTIFIED','EPOCH-CI','SITE_MAPPER_VI_V1',%s,
                     %s,%s,%s,500,1.0,0,60,1,0,'VALID',NOW()
                   )""",
                (
                    self.breaker,
                    self.source,
                    self.sample_at,
                    self.sample_at,
                    self.sample_at,
                ),
            )
            sample = {
                "bindingId": "binding-" + suffix,
                "targetId": self.device,
                "targetType": "DEVICE",
                "entityId": self.device,
                "entityKind": "DEVICE",
                "sourceIdentity": self.source,
                "receivedAt": self.sample_at.isoformat(),
                "protocol": "BFDB",
                "messageId": "gold-" + suffix,
                "reported": {},
                "breakerReadings": [
                    {
                        "deviceId": self.device,
                        "sourceIdentity": self.source,
                        "breakerId": self.breaker,
                        "rawPointId": "0_1_1",
                        "modbusPointId": "0_1_1",
                        "receivedAt": self.sample_at.isoformat(),
                        "metrics": {
                            "voltageV": {"value": 50.0, "unit": "V"},
                            "currentA": {"value": 10.0, "unit": "A"},
                            "powerW": {"value": 500.0, "unit": "W"},
                            "energyKwh": {"value": 1.0, "unit": "kWh"},
                        },
                    }
                ],
            }
            db.execute(
                """INSERT INTO telemetry_current_state (
                     target_id, target_type, source_identity, binding_id,
                     received_at, sample
                   ) VALUES (%s,'DEVICE',%s,%s,%s,%s)""",
                (
                    self.device,
                    self.source,
                    sample["bindingId"],
                    self.sample_at,
                    Jsonb(sample),
                ),
            )

            hour = self.sample_at.replace(minute=0, second=0, microsecond=0)
            db.execute(
                """INSERT INTO telemetry_rollup_hourly (
                     bucket_start, bucket_end, energy_identity_id, provenance_key,
                     source_identity, device_id, shelf_id, frame_id, panel_id,
                     raw_point_id, authority_version, epoch_id,
                     voltage_stats, current_stats, power_stats, energy_stats,
                     observation_count, quality_counts, lifecycle,
                     finalized_at, verified_at, frozen_at
                   ) VALUES (
                     %s,%s,%s,%s,%s,%s,'shelf-ci','frame-ci','panel-ci',
                     '0_1_1','SITE_MAPPER_VI_V1','EPOCH-CI',
                     %s,%s,%s,%s,1,'{}'::jsonb,'FROZEN',NOW(),NOW(),NOW()
                   )""",
                (
                    hour,
                    hour + timedelta(hours=1),
                    self.breaker,
                    "pkey-" + suffix,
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
                            "coveredSeconds": 60.0,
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
                   ON CONFLICT (dataset,resolution,range_start,range_end)
                   DO UPDATE SET lifecycle='FROZEN'""",
                (self.start, self.end),
            )
            db.execute(
                """INSERT INTO telemetry_migration_runs (
                     migration_run_id, migration_version, release_id,
                     mode, status, t0, source_inventory, report,
                     started_at, completed_at
                   ) VALUES (
                     %s,'ci-golden','ci-golden','RETENTION_ELIGIBLE','COMPLETED',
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
            db.execute(
                """INSERT INTO telemetry_dataset_watermark (
                     dataset,resolution,available_from,available_to,metadata
                   ) VALUES (
                     'telemetry_samples','RAW',%s,%s,'{}'::jsonb
                   )
                   ON CONFLICT (dataset,resolution)
                   DO UPDATE SET available_from=LEAST(
                       telemetry_dataset_watermark.available_from,
                       EXCLUDED.available_from
                     ),
                     available_to=GREATEST(
                       telemetry_dataset_watermark.available_to,
                       EXCLUDED.available_to
                     )""",
                (self.start, self.end),
            )

            thresholds = {
                "lowWaterPercent": low,
                "highWaterPercent": high,
                "emergencyWaterPercent": emergency,
                "targetFreeBytes": 300,
                "minFreeBytes": 200,
                "emergencyMinFreeBytes": 100,
                "maxChunksPerCycle": 1,
                "maxReclaimBytesPerCycle": max(
                    1_000_000_000, int(total * 0.1)
                ),
                "checkIntervalSeconds": 60,
                "allowEmergencyRawWindowBreach": False,
            }
            db.execute(
                """INSERT INTO telemetry_capacity_profiles (
                     capacity_profile_id, storage_domain, status,
                     filesystem_capacity_bytes,
                     permanent_history_horizon_years,
                     minimum_raw_window_seconds,
                     thresholds, measurements, assumptions, calculation,
                     approved_by, approved_at, approval_ref
                   ) VALUES (
                     %s,%s,'APPROVED',%s,10,0,%s,'{}'::jsonb,%s,%s,
                     'ci',NOW(),'GOLDEN-CI'
                   )""",
                (
                    self.profile_id,
                    DOMAIN,
                    total,
                    Jsonb(thresholds),
                    Jsonb(
                        {
                            "driftToleranceMultiplier": 1000000.0,
                            "driftWindowSeconds": 3600,
                            "driftObservationIntervalSeconds": 900,
                        }
                    ),
                    Jsonb(
                        {
                            "capacityFeasible": True,
                            "peakFilesystemGrowthBytesPerSecond": 1.0,
                        }
                    ),
                ),
            )
            db.execute(
                """UPDATE telemetry_retention_policy
                   SET enabled=TRUE, archive_policy='NONE',
                     retention_class='RAW_RETIRABLE',
                     updated_at=NOW(), updated_by='ci'
                   WHERE dataset='telemetry_samples'"""
            )

        frozen = post(
            "/lifecycle/freeze",
            {
                "dataset": "telemetry_samples",
                "from": self.start.isoformat(),
                "to": self.end.isoformat(),
                "actor": "ci",
            },
        )
        self.lifecycle_id = uuid.UUID(frozen["lifecycleRangeId"])
        ready = post(
            "/lifecycle/ready",
            {
                "lifecycleRangeId": str(self.lifecycle_id),
                "storageDomain": DOMAIN,
                "actor": "ci",
            },
        )
        self.assertEqual(ready["state"], "RAW_RETIREMENT_READY")

        with psycopg.connect(DSN) as db:
            db.execute(
                """INSERT INTO telemetry_guardian_authorizations (
                     authorization_id, storage_domain, acceptance_run_id,
                     capacity_profile_id, dataset_allowlist, evidence,
                     active, authorized_by
                   ) VALUES (%s,%s,%s,%s,%s,%s,TRUE,'ci')""",
                (
                    self.auth_id,
                    DOMAIN,
                    "ci-golden",
                    self.profile_id,
                    Jsonb(["telemetry_samples"]),
                    Jsonb(
                        {
                            "p1Certified": True,
                            "p2Certified": True,
                            "p3Certified": True,
                            "p4Certified": True,
                            "p5Certified": True,
                            "p6Certified": True,
                            "p7ArchiveCertified": True,
                            "p8LifecycleCertified": True,
                            "p9WireCertified": True,
                            "p10CapacityCertified": True,
                            "qdfContractsCertified": True,
                            "goldenPathCertified": True,
                            "uiHierarchyCertified": True,
                            "failureInjectionCertified": True,
                            "p11Passed": True,
                        }
                    ),
                ),
            )

    def tearDown(self):
        with psycopg.connect(DSN) as db:
            db.execute(
                "DELETE FROM telemetry_guardian_authorizations WHERE authorization_id=%s",
                (self.auth_id,),
            )
            db.execute(
                "DELETE FROM telemetry_retirement_actions WHERE cycle_id IN "
                "(SELECT cycle_id FROM telemetry_guardian_cycles WHERE storage_domain=%s)",
                (DOMAIN,),
            )
            db.execute(
                "DELETE FROM telemetry_guardian_cycles WHERE storage_domain=%s",
                (DOMAIN,),
            )
            db.execute(
                "DELETE FROM telemetry_guardian_runtime_state WHERE storage_domain=%s",
                (DOMAIN,),
            )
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
                (DOMAIN,),
            )
            db.execute(
                "DELETE FROM telemetry_capacity_observations WHERE capacity_profile_id=%s",
                (self.profile_id,),
            )
            db.execute(
                "DELETE FROM telemetry_capacity_profiles WHERE capacity_profile_id=%s",
                (self.profile_id,),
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
                "DELETE FROM telemetry_current_state WHERE source_identity=%s",
                (self.source,),
            )
            db.execute(
                "DELETE FROM telemetry_energy_state WHERE energy_identity_id=%s",
                (self.breaker,),
            )
            db.execute(
                "DELETE FROM telemetry_rollup_hourly WHERE energy_identity_id=%s",
                (self.breaker,),
            )
            db.execute(
                "DELETE FROM telemetry_samples WHERE source_identity=%s",
                (self.source,),
            )
            db.execute(
                """UPDATE telemetry_retention_policy
                   SET enabled=FALSE, archive_policy='NONE',
                     retention_class='RAW_RETIRABLE',
                     updated_at=NOW(), updated_by='ci-cleanup'
                   WHERE dataset='telemetry_samples'"""
            )

    def test_active_cycle_drops_exact_chunk_and_preserves_p1_p2_p4(self):
        os.environ["GUARDIAN_MODE"] = "ACTIVE"
        os.environ["GUARDIAN_STORAGE_DOMAIN"] = DOMAIN

        with psycopg.connect(DSN) as db:
            p1_before = db.execute(
                """SELECT energy_lifetime_kwh, last_integration_at
                   FROM telemetry_energy_state
                   WHERE energy_identity_id=%s""",
                (self.breaker,),
            ).fetchone()
            p2_before = db.execute(
                """SELECT received_at, sample
                   FROM telemetry_current_state
                   WHERE source_identity=%s""",
                (self.source,),
            ).fetchone()

        result = guardian.cycle()
        self.assertEqual(result["mode"], "ACTIVE")
        self.assertGreaterEqual(result["actions"], 1)

        with psycopg.connect(DSN) as db:
            chunk_exists = db.execute(
                """SELECT 1 FROM timescaledb_information.chunks
                   WHERE chunk_schema=%s AND chunk_name=%s""",
                (self.chunk_schema, self.chunk_name),
            ).fetchone()
            p1_after = db.execute(
                """SELECT energy_lifetime_kwh, last_integration_at
                   FROM telemetry_energy_state
                   WHERE energy_identity_id=%s""",
                (self.breaker,),
            ).fetchone()
            p2_after = db.execute(
                """SELECT received_at, sample
                   FROM telemetry_current_state
                   WHERE source_identity=%s""",
                (self.source,),
            ).fetchone()
            lifecycle_state = db.execute(
                """SELECT state FROM telemetry_lifecycle_ranges
                   WHERE lifecycle_range_id=%s""",
                (self.lifecycle_id,),
            ).fetchone()[0]
            action = db.execute(
                """SELECT state FROM telemetry_retirement_actions
                   WHERE dataset='telemetry_samples'
                     AND chunk_schema=%s AND chunk_name=%s
                   ORDER BY started_at DESC LIMIT 1""",
                (self.chunk_schema, self.chunk_name),
            ).fetchone()[0]

        self.assertIsNone(chunk_exists)
        self.assertEqual(p1_before, p1_after)
        self.assertEqual(p2_before, p2_after)
        self.assertEqual(lifecycle_state, "RAW_DROPPED")
        self.assertEqual(action, "SUCCESS")

        # P4 must still serve permanent HOURLY after the raw chunk is gone.
        query = STORE + "/canonical-history?" + urlencode(
            {
                "energyIdentityId": self.breaker,
                "from": self.start.isoformat(),
                "to": self.end.isoformat(),
                "resolution": "HOURLY",
                "pointBudget": "5000",
            }
        )
        request = Request(
            query,
            headers={"authorization": "Bearer " + TOKEN},
        )
        with urlopen(request, timeout=10) as response:
            body = json.loads(response.read().decode())
        self.assertEqual(response.status, 200)
        self.assertEqual(body["effectiveResolution"], "1h")
        self.assertIn("HOURLY", body["tiersUsed"])


if __name__ == "__main__":
    unittest.main(verbosity=2)
