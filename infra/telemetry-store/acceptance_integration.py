"""P11 acceptance-ledger security boundary tests.

These tests validate that evidence accounting cannot authorize Guardian ACTIVE
by omission. Functional P1-P10 behavior is tested by their dedicated suites.
"""

import importlib
import os
import uuid
import unittest
from datetime import datetime, timezone

import psycopg
from psycopg.types.json import Jsonb

acceptance = importlib.import_module("acceptance")
DSN = os.environ["TIMESCALE_DSN"]


class AcceptanceTests(unittest.TestCase):
    def setUp(self):
        suffix = uuid.uuid4().hex
        self.domain = "ci-p11-" + suffix
        self.profile_id = uuid.uuid4()
        self.run_id = None

        with psycopg.connect(DSN) as db:
            actual_capacity = 1_000_000_000_000
            db.execute(
                """INSERT INTO telemetry_capacity_profiles (
                     capacity_profile_id, storage_domain, status,
                     filesystem_capacity_bytes,
                     permanent_history_horizon_years,
                     minimum_raw_window_seconds,
                     thresholds, measurements, assumptions, calculation,
                     approved_by, approved_at, approval_ref
                   ) VALUES (
                     %s,%s,'APPROVED',%s,10,2592000,
                     %s,'{}'::jsonb,%s,%s,'ci',NOW(),'P11-CI'
                   )""",
                (
                    self.profile_id,
                    self.domain,
                    actual_capacity,
                    Jsonb(
                        {
                            "lowWaterPercent": 65.0,
                            "highWaterPercent": 75.0,
                            "emergencyWaterPercent": 85.0,
                            "targetFreeBytes": 350_000_000_000,
                            "minFreeBytes": 250_000_000_000,
                            "emergencyMinFreeBytes": 150_000_000_000,
                            "maxChunksPerCycle": 1,
                            "maxReclaimBytesPerCycle": 10_000_000_000,
                            "checkIntervalSeconds": 60,
                            "allowEmergencyRawWindowBreach": False,
                        }
                    ),
                    Jsonb(
                        {
                            "driftToleranceMultiplier": 2.0,
                            "driftWindowSeconds": 3600,
                            "driftObservationIntervalSeconds": 900,
                        }
                    ),
                    Jsonb({"capacityFeasible": True}),
                ),
            )
            db.execute(
                """INSERT INTO telemetry_migration_runs (
                     migration_run_id, migration_version, release_id,
                     mode, status, t0, source_inventory, report,
                     started_at, completed_at
                   ) VALUES (
                     %s,'ci','ci','RETENTION_ELIGIBLE','COMPLETED',
                     NOW(),'{}'::jsonb,'{}'::jsonb,NOW(),NOW()
                   )""",
                (uuid.uuid4(),),
            )

    def tearDown(self):
        with psycopg.connect(DSN) as db:
            if self.run_id:
                db.execute(
                    "DELETE FROM telemetry_acceptance_artifacts WHERE acceptance_run_id=%s",
                    (self.run_id,),
                )
                db.execute(
                    "DELETE FROM telemetry_acceptance_gate_results WHERE acceptance_run_id=%s",
                    (self.run_id,),
                )
                db.execute(
                    "DELETE FROM telemetry_acceptance_runs WHERE acceptance_run_id=%s",
                    (self.run_id,),
                )
            db.execute(
                "DELETE FROM telemetry_guardian_authorizations WHERE storage_domain=%s",
                (self.domain,),
            )
            db.execute(
                "DELETE FROM telemetry_lifecycle_safety WHERE storage_domain=%s",
                (self.domain,),
            )
            db.execute(
                "DELETE FROM telemetry_capacity_profiles WHERE capacity_profile_id=%s",
                (self.profile_id,),
            )
            # Remove only this test's synthetic migration.
            db.execute(
                """DELETE FROM telemetry_migration_runs
                   WHERE migration_version='ci' AND release_id='ci'
                     AND source_inventory='{}'::jsonb"""
            )

    def start(self):
        result = acceptance.start_run(
            DSN,
            release_sha="a" * 40,
            environment_id="ci",
            storage_domain=self.domain,
            schema_version="015",
            capacity_profile_id=self.profile_id,
            modbus_contract_version="1.3",
            modbus_contract_sha256="b" * 64,
            config_hashes={"compose": "c" * 64},
            applicability_context={
                "archivePolicy": "NONE",
                "authorityFailoverEnabled": False,
                "meterResetEnabled": False,
                "rehydrationEnabled": False,
                "localArchiveStaging": False,
                "sourceCaptureRequired": False,
            },
            operator_identity="ci",
        )
        self.run_id = uuid.UUID(result["acceptanceRunId"])
        return result

    def test_required_gate_cannot_be_not_applicable(self):
        self.start()
        with self.assertRaises(acceptance.AcceptanceConflict):
            acceptance.record_gate(
                DSN,
                self.run_id,
                "E-01",
                "NOT_APPLICABLE",
                {"rationale": "attempted bypass"},
                "ci",
            )

    def test_conditional_gate_can_be_not_applicable_only_with_rationale(self):
        self.start()
        with self.assertRaises(ValueError):
            acceptance.record_gate(
                DSN,
                self.run_id,
                "E-14",
                "NOT_APPLICABLE",
                {},
                "ci",
            )
        result = acceptance.record_gate(
            DSN,
            self.run_id,
            "E-14",
            "NOT_APPLICABLE",
            {"rationale": "authority failover is disabled"},
            "ci",
        )
        self.assertFalse(result["required"])

    def test_pass_requires_objective_evidence(self):
        self.start()
        with self.assertRaises(ValueError):
            acceptance.record_gate(
                DSN,
                self.run_id,
                "E-01",
                "PASS",
                {},
                "ci",
            )

    def test_incomplete_run_cannot_finalize_or_authorize_active(self):
        self.start()
        acceptance.record_gate(
            DSN,
            self.run_id,
            "E-01",
            "PASS",
            {"test": "canonical_atomic_integration.py", "case": "first-anchor"},
            "ci",
        )
        result = acceptance.finalize_run(DSN, self.run_id)
        self.assertEqual(result["status"], "BLOCKED")
        self.assertTrue(result["missingGates"])

        with self.assertRaises(acceptance.AcceptanceConflict):
            acceptance.authorize_guardian(
                DSN,
                self.run_id,
                ["telemetry_samples"],
                authorized_by="ci",
                authorization_ref="CI-UNAUTHORIZED",
            )

    def test_complete_required_registry_can_pass_but_range_readiness_still_blocks_authorization(self):
        self.start()
        contract = acceptance.load_contract()
        context = {
            "archivePolicy": "NONE",
            "authorityFailoverEnabled": False,
            "meterResetEnabled": False,
            "rehydrationEnabled": False,
            "localArchiveStaging": False,
            "sourceCaptureRequired": False,
        }
        for gate in contract["gates"]:
            gate_id = gate["gateId"]
            if acceptance.gate_required(gate_id, context):
                acceptance.record_gate(
                    DSN,
                    self.run_id,
                    gate_id,
                    "PASS",
                    {
                        "test": "ci-registry-completeness",
                        "gateId": gate_id,
                        "objectiveEvidence": True,
                    },
                    "ci",
                )
            else:
                acceptance.record_gate(
                    DSN,
                    self.run_id,
                    gate_id,
                    "NOT_APPLICABLE",
                    {"rationale": "disabled by explicit CI applicability context"},
                    "ci",
                )

        result = acceptance.finalize_run(DSN, self.run_id)
        self.assertEqual(result["status"], "PASSED")
        self.assertEqual(
            result["certificationState"],
            "ACTIVE_RETENTION_CERTIFIED",
        )

        with psycopg.connect(DSN) as db:
            db.execute(
                """UPDATE telemetry_retention_policy
                   SET enabled=TRUE, archive_policy='NONE',
                     retention_class='RAW_RETIRABLE'
                   WHERE dataset='telemetry_samples'"""
            )
        try:
            with self.assertRaises(acceptance.AcceptanceConflict):
                acceptance.authorize_guardian(
                    DSN,
                    self.run_id,
                    ["telemetry_samples"],
                    authorized_by="ci",
                    authorization_ref="CI-NO-READY-RANGE",
                )
        finally:
            with psycopg.connect(DSN) as db:
                db.execute(
                    """UPDATE telemetry_retention_policy
                       SET enabled=FALSE, archive_policy='NONE',
                         retention_class='RAW_RETIRABLE'
                       WHERE dataset='telemetry_samples'"""
                )

    def test_archive_policy_context_drift_is_hard_failure(self):
        self.start()
        with psycopg.connect(DSN) as db:
            db.execute(
                """UPDATE telemetry_retention_policy
                   SET enabled=TRUE, archive_policy='REQUIRED'
                   WHERE dataset='telemetry_samples'"""
            )
        try:
            result = acceptance.finalize_run(DSN, self.run_id)
            self.assertEqual(result["status"], "FAILED")
            self.assertIn("ARCHIVE_POLICY_CONTEXT_DRIFT", result["hardFailures"])
        finally:
            with psycopg.connect(DSN) as db:
                db.execute(
                    """UPDATE telemetry_retention_policy
                       SET enabled=FALSE, archive_policy='NONE'
                       WHERE dataset='telemetry_samples'"""
                )


if __name__ == "__main__":
    unittest.main(verbosity=2)
