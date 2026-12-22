"""Regression for BFDB counter reuse, with no production database access."""
import hashlib
import importlib.util
import os
import uuid
import sys
import types
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch


def load_canonical():
    fake_psycopg = types.ModuleType("psycopg")
    fake_psycopg.__path__ = []
    fake_types = types.ModuleType("psycopg.types")
    fake_types.__path__ = []
    fake_json = types.ModuleType("psycopg.types.json")
    fake_json.Jsonb = lambda value: value
    router = types.ModuleType("history_router")
    router.record_watermark = lambda *_: None
    spec = importlib.util.spec_from_file_location(
        "canonical_counter_reuse_under_test", Path(__file__).with_name("canonical.py")
    )
    module = importlib.util.module_from_spec(spec)
    with patch.dict(sys.modules, {
        "psycopg": fake_psycopg,
        "psycopg.types": fake_types,
        "psycopg.types.json": fake_json,
        "history_router": router,
    }):
        spec.loader.exec_module(module)
    return module


C = load_canonical()
UTC = timezone.utc
SOURCE = "gateway-test"
IDENTITY = "breaker-test"
OLD = datetime(2026, 12, 17, 23, 20, tzinfo=UTC)
FRESH = datetime(2026, 12, 22, 15, 5, tzinfo=UTC)


class RecordingConnection:
    """Model existing rows and assert the actual SQL write paths/parameters."""
    def __init__(self, source=SOURCE, identity=IDENTITY, last=OLD):
        self.source = source
        self.identity = identity
        self.state = [
            "CERTIFIED", "EPOCH-0001", "SITE_MAPPER_VI_V1", source,
            None, last, last, last, 100.0, 123.456, 0.0, 60.0, 1, 0,
            "VALID", "cal-v1",
        ]
        self.events = {}
        self.inserts = 0
        self.updates = 0
        self.result = None

    def execute(self, sql, params):
        sql = " ".join(sql.split())
        self.result = None
        if sql.startswith("SELECT baseline_status"):
            self.result = tuple(self.state)
        elif sql.startswith("SELECT payload_hash"):
            self.result = self.events.get(params[1])
        elif sql.startswith("INSERT INTO telemetry_energy_events"):
            assert params[0] == self.identity
            assert params[1] not in self.events
            self.events[params[1]] = (params[2], params[9], params[8], params[5])
            self.inserts += 1
        elif sql.startswith("UPDATE telemetry_energy_state"):
            assert params[-1] == self.identity
            self.state[3:16] = list(params[:-1])
            self.updates += 1
        else:
            raise AssertionError("Unexpected SQL: " + sql)
        return self

    def fetchone(self):
        return self.result


def project(db, observed, received=None, msgid="132", current=2.0, protocol="BFDB",
            source_observed=True):
    received = received or observed
    sample = {"protocol": protocol, "messageId": msgid}
    if source_observed:
        sample["sourceObservedAt"] = observed.isoformat()
    return C.project_energy(
        db, sample, db.identity, db.source, received, observed, 50.0,
        current, "cal-v1", 360, None,
    )


class CounterReuseTests(unittest.TestCase):
    def seed(self, source=SOURCE, identity=IDENTITY):
        db = RecordingConnection(source, identity, OLD - timedelta(minutes=5))
        project(db, OLD)
        old_key = hashlib.sha256(
            f"message:{source}:132:{identity}".encode()
        ).hexdigest()
        self.assertIn(old_key, db.events)
        return db, old_key

    def test_restart_preserves_legacy_and_gap_does_not_add_energy(self):
        # Full installed-breaker population: independent synthetic identities.
        for source, count in (("qdf2", 26), ("qdf4", 14), ("qdf5", 39)):
            for i in range(count):
                with self.subTest(source=source, breaker=i):
                    db, old_key = self.seed(source, f"{source}-{i}")
                    legacy = db.events[old_key]
                    before = db.state[9]
                    result = project(db, FRESH)
                    self.assertEqual(result["disposition"], "GAP_REANCHOR")
                    self.assertEqual(result["energyLifetimeKwh"], before)
                    self.assertIsNone(result["energyDeltaKwh"])
                    self.assertEqual(db.events[old_key], legacy)
                    self.assertEqual(len(db.events), 2)
                    self.assertEqual(db.state[5], FRESH)

    def test_legacy_exact_replay_is_idempotent(self):
        db, _ = self.seed()
        before = (db.inserts, db.updates, db.state[9])
        project(db, OLD)
        self.assertEqual((db.inserts, db.updates, db.state[9]), before)

    def test_v2_exact_parent_point_retry_is_idempotent(self):
        db, _ = self.seed()
        project(db, FRESH)
        before = (db.inserts, db.updates, db.state[9])
        project(db, FRESH)
        self.assertEqual((db.inserts, db.updates, db.state[9]), before)

    def test_new_packet_accumulates_only_after_fresh_anchor(self):
        db, _ = self.seed()
        anchor = project(db, FRESH)
        next_at = FRESH + timedelta(minutes=5)
        next_result = project(db, next_at, msgid="133")
        self.assertEqual(next_result["disposition"], "INTEGRATED")
        self.assertAlmostEqual(next_result["energyDeltaKwh"], 100 * 300 / 3600000)
        self.assertAlmostEqual(next_result["energyLifetimeKwh"],
                               anchor["energyLifetimeKwh"] + 100 * 300 / 3600000)

    def test_conflicting_same_observation_is_rejected(self):
        db, _ = self.seed()
        project(db, FRESH)
        before = (db.inserts, db.updates, db.state[9])
        for observed in (OLD, FRESH):
            with self.assertRaises(C.CanonicalConflict):
                project(db, observed, current=3.0)
        self.assertEqual((db.inserts, db.updates, db.state[9]), before)

    def test_delayed_retransmission_is_not_new_energy(self):
        db, _ = self.seed()
        project(db, FRESH)
        before = (db.inserts, db.updates, db.state[9])
        for observed, received in (
            (FRESH, FRESH + timedelta(seconds=5)),
            (OLD + timedelta(seconds=1), FRESH + timedelta(seconds=10)),
            (FRESH - timedelta(seconds=5), FRESH + timedelta(seconds=5)),
        ):
            with self.assertRaises(C.CanonicalConflict):
                project(db, observed, received)
        self.assertEqual((db.inserts, db.updates, db.state[9]), before)

    def test_missing_timestamp_and_non_bfdb_collision_fail_closed(self):
        db, _ = self.seed()
        for kwargs in ({"source_observed": False}, {"protocol": "GENERIC"}):
            with self.assertRaises(C.CanonicalConflict):
                project(db, FRESH, **kwargs)
        self.assertEqual(db.inserts, 1)


@unittest.skipUnless(os.environ.get("COUNTER_REUSE_TEST_DSN"),
                     "requires disposable CI TimescaleDB")
class RealTimescaleCounterReuseTests(unittest.TestCase):
    def test_79_breakers_legacy_rows_exact_retry_and_gap(self):
        import psycopg
        import canonical
        dsn = os.environ["COUNTER_REUSE_TEST_DSN"]
        run = uuid.uuid4().hex
        with psycopg.connect(dsn) as conn:
            # Fixture only, always rolled back, even on failure.
            with conn.transaction(force_rollback=True):
                for qdf, count in (("qdf2", 26), ("qdf4", 14), ("qdf5", 39)):
                    source = f"ci-counter-{run}-{qdf}"
                    for i in range(count):
                        identity = f"{source}-{i}"
                        conn.execute(
                            """
                            INSERT INTO telemetry_energy_state (
                              energy_identity_id, baseline_status, source_identity,
                              last_integration_at, last_observed_at, last_received_at,
                              last_power_w, energy_lifetime_kwh, quality, calibration_version
                            ) VALUES (%s,'CERTIFIED',%s,%s,%s,%s,100,123.456,'VALID','cal-v1')
                            """,
                            (identity, source, OLD - timedelta(minutes=5),
                             OLD - timedelta(minutes=5), OLD - timedelta(minutes=5)),
                        )

                        def send(observed, msgid="132", current=2.0):
                            return canonical.project_energy(
                                conn,
                                {"protocol": "BFDB", "messageId": msgid,
                                 "sourceObservedAt": observed.isoformat()},
                                identity, source, observed, observed, 50.0, current,
                                "cal-v1", 360,
                            )

                        legacy = send(OLD)
                        legacy_key = hashlib.sha256(
                            f"message:{source}:132:{identity}".encode()
                        ).hexdigest()
                        before = conn.execute(
                            "SELECT to_jsonb(e) FROM telemetry_energy_events e "
                            "WHERE energy_identity_id=%s AND event_key=%s",
                            (identity, legacy_key),
                        ).fetchone()[0]
                        fresh = send(FRESH)
                        self.assertEqual(fresh["disposition"], "GAP_REANCHOR")
                        self.assertEqual(fresh["energyLifetimeKwh"],
                                         legacy["energyLifetimeKwh"])
                        self.assertIsNone(fresh["energyDeltaKwh"])
                        self.assertEqual(send(FRESH), fresh)
                        self.assertEqual(conn.execute(
                            "SELECT count(*) FROM telemetry_energy_events "
                            "WHERE energy_identity_id=%s", (identity,),
                        ).fetchone()[0], 2)
                        with self.assertRaises(canonical.CanonicalConflict):
                            send(FRESH, current=3.0)
                        next_result = send(FRESH + timedelta(minutes=5), msgid="133")
                        self.assertAlmostEqual(next_result["energyDeltaKwh"], 100 * 300 / 3600000)
                        self.assertEqual(conn.execute(
                            "SELECT to_jsonb(e) FROM telemetry_energy_events e "
                            "WHERE energy_identity_id=%s AND event_key=%s",
                            (identity, legacy_key),
                        ).fetchone()[0], before)
                self.assertEqual(conn.execute(
                    "SELECT count(*) FROM telemetry_energy_events "
                    "WHERE source_identity LIKE %s", (f"ci-counter-{run}-%",),
                ).fetchone()[0], 79 * 3)
            self.assertEqual(conn.execute(
                "SELECT count(*) FROM telemetry_energy_events "
                "WHERE source_identity LIKE %s", (f"ci-counter-{run}-%",),
            ).fetchone()[0], 0)


if __name__ == "__main__":
    unittest.main()
