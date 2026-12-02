"""Regression checks for the Site Mapper Timescale entity-history query.

Mock only the DB transport; production query text and arguments are exercised.
A real TimescaleDB smoke test is still required for deployment certification.
"""

import importlib.util
from datetime import datetime, timezone
import os
import sys
import types
import unittest
from pathlib import Path
from unittest.mock import patch


class FakeConnection:
    def __init__(self):
        self.executed = []
        self.fetchone_results = []

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, traceback):
        return False

    def execute(self, sql, params):
        self.executed.append((sql, params))
        return self

    def fetchall(self):
        return [({"sourceIdentity": "EMU-BFDB-03"},)]

    def fetchone(self):
        return self.fetchone_results.pop(0) if self.fetchone_results else None


class EntityHistoryQueryTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        # The query is exercised without a live database or extra CI packages.
        fake_psycopg = types.ModuleType("psycopg")
        fake_psycopg.__path__ = []
        fake_types = types.ModuleType("psycopg.types")
        fake_types.__path__ = []
        fake_json = types.ModuleType("psycopg.types.json")
        fake_json.Jsonb = lambda value: value

        cls.connection = FakeConnection()
        fake_psycopg.connect = lambda _: cls.connection
        modules = {
            "psycopg": fake_psycopg,
            "psycopg.types": fake_types,
            "psycopg.types.json": fake_json,
        }
        source = Path(__file__).with_name("app.py")
        spec = importlib.util.spec_from_file_location("site_mapper_history_under_test", source)
        with patch.dict(sys.modules, modules), patch.dict(os.environ, {"TIMESCALE_DSN": "postgresql://example/test"}):
            module = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(module)
        cls.app = module

    def setUp(self):
        self.connection.executed.clear()
        self.connection.fetchone_results.clear()

    def test_all_history_windows_use_a_single_bucket_expression(self):
        for window, (range_interval, bucket_interval) in self.app.WINDOWS.items():
            with self.subTest(window=window):
                result = self.app.query_entity_history("device-01", "DEVICE", window)
                self.assertEqual(result, [{"sourceIdentity": "EMU-BFDB-03"}])
                self.assertEqual(len(self.connection.executed), 1)
                sql, params = self.connection.executed.pop()
                self.assertEqual(params, (bucket_interval, "device-01", "DEVICE", range_interval))
                self.assertEqual(sql.count("%s"), 4)
                self.assertEqual(sql.count("time_bucket("), 1)
                self.assertIn("time_bucket(%s::interval, received_at) AS bucket", sql)
                self.assertIn("DISTINCT ON (bucket, source_identity, binding_id)", sql)
                self.assertIn(
                    "ORDER BY bucket DESC, source_identity, binding_id, received_at DESC",
                    sql,
                )
                self.assertIn(") recent ORDER BY received_at ASC", sql)


    def test_latest_entity_query_reads_p2_only_after_read_primary_cutover(self):
        self.connection.fetchone_results[:] = [("NEW_READ_PRIMARY",)]
        self.app.query_latest_entity_samples(["feed-A", "feed-B"], "ACCESS_PORT")
        self.assertEqual(len(self.connection.executed), 2)
        mode_sql, _ = self.connection.executed[0]
        sql, params = self.connection.executed[-1]
        self.assertIn("FROM telemetry_migration_runs", mode_sql)
        self.assertEqual(params, ("ACCESS_PORT", ["feed-A", "feed-B"]))
        self.assertIn("FROM telemetry_current_state", sql)
        self.assertIn("target_id = ANY(%s)", sql)
        self.assertNotIn("telemetry_entity_samples", sql)
        self.assertNotIn("NOW() - INTERVAL", sql)

    def test_latest_entity_query_keeps_legacy_recovery_before_cutover(self):
        self.app.query_latest_entity_samples(["feed-A"], "ACCESS_PORT")
        self.assertEqual(len(self.connection.executed), 2)
        mode_sql, _ = self.connection.executed[0]
        sql, params = self.connection.executed[-1]
        self.assertIn("FROM telemetry_migration_runs", mode_sql)
        self.assertEqual(params, ("ACCESS_PORT", ["feed-A"]))
        self.assertIn("FROM telemetry_entity_samples", sql)
        self.assertIn("NOW() - INTERVAL '7 days'", sql)
        self.assertNotIn("FROM telemetry_current_state", sql)

    def test_equipment_history_uses_p4_only_after_cutover(self):
        self.connection.fetchone_results[:] = [("RETENTION_ELIGIBLE",)]
        canonical = {
            "points": [
                {
                    "bucketStart": "2026-12-01T10:00:00+00:00",
                    "bucketEnd": "2026-12-01T11:00:00+00:00",
                    "provenance": {"sourceIdentity": "EMU-BFDB-03"},
                    "voltage": {"avgValue": 53.1},
                    "current": {"avgValue": 8.2},
                    "power": {"avgValue": 435.42},
                    "energy": {"energyDeltaKwh": 0.43542},
                }
            ]
        }
        with patch.object(self.app, "query_canonical_history", return_value=canonical) as query:
            result = self.app.query_entity_history("breaker-01", "EQUIPMENT", "24h")
        self.assertEqual(len(result), 1)
        self.assertEqual(result[0]["reported"]["energyDeltaKwh"]["value"], 0.43542)
        self.assertNotIn("energyKwh", result[0]["reported"])
        query.assert_called_once()
        self.assertIn("FROM telemetry_migration_runs", self.connection.executed[0][0])

    def test_bdfb_history_uses_p4_compatibility_projection_after_cutover(self):
        self.connection.fetchone_results[:] = [("NEW_READ_PRIMARY",)]
        with patch.object(
            self.app,
            "_resolve_energy_identities",
            return_value={"0_1_1": "breaker-01", "0_1_2": "breaker-02"},
        ), patch.object(
            self.app,
            "query_history_legacy_aggregate",
            return_value=[
                {
                    "observedAt": "2026-12-01T10:00:00+00:00",
                    "voltageV": 53.0,
                    "currentA": 8.0,
                    "powerW": 424.0,
                    "energyKwh": 0.2,
                    "activeBreakers": 2,
                }
            ],
        ) as query:
            result = self.app.query_history(
                "EMU-BFDB-03",
                "24h",
                ["0_1_1", "0_1_2"],
            )
        self.assertEqual(result[0]["energyKwh"], 0.2)
        self.assertEqual(result[0]["activeBreakers"], 2)
        query.assert_called_once()
        self.assertIn("FROM telemetry_migration_runs", self.connection.executed[0][0])


    def test_snmp_series_queries_raw_paired_current_voltage_and_bounded_energy(self):
        now = datetime(2026, 10, 22, 14, 39, 9, tzinfo=timezone.utc)
        self.connection.fetchall = lambda: [(
            now, now, 214.9, -53.2, 11432.68, 0.0019, 60, 3, 3
        )]
        try:
            result = self.app.query_snmp_feed_series("shunt-A", "EMU-DELTA-BFDB-01", "24h")
        finally:
            del self.connection.fetchall
        self.assertEqual(result[0]["currentA"], 214.9)
        self.assertEqual(result[0]["voltageV"], -53.2)
        self.assertEqual(result[0]["estimatedEnergyKwh"], 0.0019)
        self.assertEqual(result[0]["coveredSeconds"], 60.0)
        self.assertEqual(result[0]["pairedSampleCount"], 3)
        sql, params = self.connection.executed[-1]
        self.assertEqual(params, ("shunt-A", "EMU-DELTA-BFDB-01", "24 hours", "5 minutes"))
        self.assertIn("source_identity = %s", sql)
        self.assertIn("sample->'reported'->'currentA'", sql)
        self.assertIn("sample->'reported'->'voltageV'", sql)
        self.assertIn("LAG(power_w)", sql)
        self.assertIn("<= 120", sql)
        self.assertIn("ABS(voltage_v)", sql)
        self.assertIn("time_bucket(%s::interval, received_at)", sql)
        self.assertIn("paired_count", sql)

    def test_durable_snmp_energy_reads_seeded_state_without_history_scan(self):
        now = datetime(2026, 11, 18, 19, 0, 0, tzinfo=timezone.utc)
        self.connection.fetchone_results[:] = [(now, 2.75, 3600.0, 120)]
        result = self.app.query_snmp_feed_total_energy("feed-A", "ELTEK-QDF-2")
        self.assertEqual(result["estimatedEnergyKwh"], 2.75)
        self.assertEqual(result["integratedIntervals"], 120)
        self.assertEqual(len(self.connection.executed), 1)
        sql, params = self.connection.executed[0]
        self.assertIn("FROM snmp_feed_energy_state", sql)
        self.assertNotIn("telemetry_entity_samples", sql)
        self.assertEqual(params, ("feed-A", "ELTEK-QDF-2"))

    def test_incremental_snmp_energy_uses_trapezoid_and_bounded_gap(self):
        previous = datetime(2026, 11, 18, 19, 0, 0, tzinfo=timezone.utc)
        received = datetime(2026, 11, 18, 19, 0, 30, tzinfo=timezone.utc)
        self.connection.fetchone_results[:] = [(previous, 1000.0, 1.0, 60.0, 2)]
        self.app.update_existing_snmp_energy_state(
            self.connection,
            "feed-A",
            "ELTEK-QDF-2",
            received,
            {
                "currentA": {"value": 20.0},
                "voltageV": {"value": -50.0},
            },
        )
        update_sql, params = self.connection.executed[-1]
        self.assertIn("UPDATE snmp_feed_energy_state", update_sql)
        self.assertAlmostEqual(params[2], 1.0 + (1000.0 * 30.0 / 3600000.0))
        self.assertEqual(params[3], 90.0)
        self.assertEqual(params[4], 3)

    def test_distinct_on_does_not_order_by_separately_bound_bucket_expression(self):
        self.app.query_entity_history("device-01", "DEVICE", "24h")
        sql, _ = self.connection.executed[-1]
        self.assertNotIn("ORDER BY time_bucket(", sql)
        self.assertNotIn("DISTINCT ON (time_bucket(", sql)


if __name__ == "__main__":
    unittest.main()
