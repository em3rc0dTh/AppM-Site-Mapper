"""P6 operator-control and failure-injection integration tests."""

import importlib
import os
import uuid
import unittest
from datetime import datetime, timedelta, timezone

import psycopg

guardian = importlib.import_module("guardian")
guardianctl = importlib.import_module("guardianctl")
DSN = os.environ["TIMESCALE_DSN"]
DOMAIN = "ci-control-" + uuid.uuid4().hex


class GuardianControlTests(unittest.TestCase):
    def tearDown(self):
        with psycopg.connect(DSN) as db:
            db.execute(
                "DELETE FROM telemetry_guardian_admin_events WHERE storage_domain=%s",
                (DOMAIN,),
            )
            db.execute(
                "DELETE FROM telemetry_retention_holds WHERE actor='ci-control'"
            )
            db.execute(
                """DELETE FROM telemetry_retirement_actions
                   WHERE cycle_id IN (
                     SELECT cycle_id
                     FROM telemetry_guardian_cycles
                     WHERE storage_domain=%s
                   )""",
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

    def test_manual_pause_forces_observe_before_capacity_or_delete_logic(self):
        with psycopg.connect(DSN) as db:
            state = guardianctl.pause(
                db, DOMAIN, "ci-control", "failure-injection pause"
            )
            self.assertTrue(state["runtime"]["manualPause"])

        original_domain = os.environ.get("GUARDIAN_STORAGE_DOMAIN")
        original_mode = os.environ.get("GUARDIAN_MODE")
        try:
            os.environ["GUARDIAN_STORAGE_DOMAIN"] = DOMAIN
            os.environ["GUARDIAN_MODE"] = "ACTIVE"
            result = guardian.cycle()
        finally:
            if original_domain is None:
                os.environ.pop("GUARDIAN_STORAGE_DOMAIN", None)
            else:
                os.environ["GUARDIAN_STORAGE_DOMAIN"] = original_domain
            if original_mode is None:
                os.environ.pop("GUARDIAN_MODE", None)
            else:
                os.environ["GUARDIAN_MODE"] = original_mode

        self.assertEqual(result["mode"], "OBSERVE")
        self.assertEqual(result["pressure"], "PAUSED")

    def test_hold_blocks_overlapping_range(self):
        start = datetime.now(timezone.utc) - timedelta(days=10)
        end = start + timedelta(days=1)
        with psycopg.connect(DSN) as db:
            created = guardianctl.add_hold(
                db,
                DOMAIN,
                "telemetry_samples",
                start,
                end,
                "ci-control",
                "legal/operator hold injection",
            )
            hold_id = uuid.UUID(created["holdId"])
            self.assertEqual(
                guardian._holds(db, "telemetry_samples", start, end),
                1,
            )
            guardianctl.release_hold(
                db,
                DOMAIN,
                hold_id,
                "ci-control",
                "release test hold",
            )
            self.assertEqual(
                guardian._holds(db, "telemetry_samples", start, end),
                0,
            )

    def test_advisory_lock_allows_only_one_destructive_leader(self):
        first = psycopg.connect(DSN)
        second = psycopg.connect(DSN)
        try:
            self.assertTrue(
                first.execute(
                    "SELECT pg_try_advisory_lock(%s)",
                    (guardian.LOCK_KEY,),
                ).fetchone()[0]
            )
            self.assertFalse(
                second.execute(
                    "SELECT pg_try_advisory_lock(%s)",
                    (guardian.LOCK_KEY,),
                ).fetchone()[0]
            )
        finally:
            try:
                first.execute(
                    "SELECT pg_advisory_unlock(%s)",
                    (guardian.LOCK_KEY,),
                )
            except Exception:
                pass
            first.close()
            second.close()

    def test_unfinished_intent_is_reconciled_before_retry(self):
        cycle_id = uuid.uuid4()
        action_id = uuid.uuid4()
        with psycopg.connect(DSN) as db:
            db.execute(
                """INSERT INTO telemetry_guardian_cycles (
                     cycle_id, storage_domain, guardian_version, mode,
                     pressure_state, filesystem_before
                   ) VALUES (
                     %s,%s,'ci','ACTIVE','HIGH','{}'::jsonb
                   )""",
                (cycle_id, DOMAIN),
            )
            db.execute(
                """INSERT INTO telemetry_retirement_actions (
                     action_id, cycle_id, dataset, chunk_schema, chunk_name,
                     range_start, range_end, state, reason,
                     eligibility_evidence, filesystem_before
                   ) VALUES (
                     %s,%s,'telemetry_samples','_timescaledb_internal',
                     'definitely_missing_ci_chunk',
                     %s,%s,'INTENT','crash-injection',
                     '{}'::jsonb,'{}'::jsonb
                   )""",
                (
                    action_id,
                    cycle_id,
                    datetime(1990,1,1,tzinfo=timezone.utc),
                    datetime(1990,1,2,tzinfo=timezone.utc),
                ),
            )
            guardian._reconcile_unfinished_intents(db)
            state = db.execute(
                """SELECT state
                   FROM telemetry_retirement_actions
                   WHERE action_id=%s""",
                (action_id,),
            ).fetchone()[0]
        self.assertEqual(state, "RECONCILED")

    def test_unavailable_filesystem_probe_fails_instead_of_guessing(self):
        with self.assertRaises((FileNotFoundError, OSError)):
            guardian.filesystem_snapshot(
                "/path/that/does/not/exist/site-mapper-ci"
            )

    def test_industrial_observations_cannot_be_made_retirable(self):
        with psycopg.connect(DSN) as db:
            with self.assertRaises(ValueError):
                guardianctl.set_policy(
                    db,
                    DOMAIN,
                    "industrial_observations",
                    "RAW_RETIRABLE",
                    "NONE",
                    True,
                    "ci-control",
                    "attempt unsafe policy",
                )


if __name__ == "__main__":
    unittest.main(verbosity=2)
