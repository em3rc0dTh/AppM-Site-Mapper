import hashlib
import json
import math
import uuid
from datetime import datetime, timedelta, timezone

import psycopg
from psycopg.types.json import Jsonb

from canonical import (
    legacy_energy_baseline_before,
    upsert_current_state,
)
from rollups import advance_lifecycle, materialize_coarse, materialize_hourly


UTC = timezone.utc
MIGRATION_VERSION = "telemetry-hardening-p5-v1"
MODE_ORDER = [
    "LEGACY_ONLY",
    "DUAL_WRITE_SHADOW",
    "NEW_READ_SHADOW",
    "NEW_READ_PRIMARY",
    "RETENTION_ELIGIBLE",
]


class MigrationConflict(Exception):
    pass


def _utc(value):
    if not isinstance(value, datetime) or value.tzinfo is None:
        raise ValueError("timezone-aware timestamp required")
    return value.astimezone(UTC)


def _table_inventory(conn, table, time_column=None):
    exists = conn.execute("SELECT to_regclass(%s)", (table,)).fetchone()[0]
    if exists is None:
        return {"exists": False, "rows": 0}
    rows = int(conn.execute(f"SELECT count(*) FROM {table}").fetchone()[0])
    result = {"exists": True, "rows": rows}
    if time_column:
        bounds = conn.execute(
            f"SELECT min({time_column}), max({time_column}) FROM {table}"
        ).fetchone()
        result["from"] = bounds[0].isoformat() if bounds[0] else None
        result["to"] = bounds[1].isoformat() if bounds[1] else None
    return result


def inventory(conn):
    result = {
        "telemetry_samples": _table_inventory(conn, "telemetry_samples", "observed_at"),
        "telemetry_entity_samples": _table_inventory(
            conn, "telemetry_entity_samples", "received_at"
        ),
        "industrial_observations": _table_inventory(
            conn, "industrial_observations", "received_at"
        ),
        "snmp_feed_energy_state": _table_inventory(conn, "snmp_feed_energy_state"),
        "telemetry_energy_state": _table_inventory(conn, "telemetry_energy_state"),
        "telemetry_current_state": _table_inventory(conn, "telemetry_current_state"),
    }
    result["sources"] = [
        row[0]
        for row in conn.execute(
            """
            SELECT DISTINCT source_identity
            FROM telemetry_samples
            WHERE source_identity IS NOT NULL
            ORDER BY source_identity
            LIMIT 10000
            """
        ).fetchall()
    ]
    result["breakerCount"] = int(
        conn.execute(
            """
            SELECT count(DISTINCT breaker_id)
            FROM telemetry_samples
            WHERE breaker_id IS NOT NULL
            """
        ).fetchone()[0]
    )
    return result


def start_run(
    dsn,
    release_id,
    operator_identity=None,
    t0=None,
    source_capture_inventory=None,
):
    if not isinstance(release_id, str) or not release_id.strip():
        raise ValueError("release_id required")
    t0 = _utc(t0 or datetime.now(UTC))
    run_id = uuid.uuid4()
    with psycopg.connect(dsn) as conn:
        active = conn.execute(
            """
            SELECT migration_run_id
            FROM telemetry_migration_runs
            WHERE status = 'RUNNING'
            FOR UPDATE
            """
        ).fetchone()
        if active:
            raise MigrationConflict("MIGRATION_ALREADY_RUNNING")
        source_inventory = inventory(conn)
        if source_capture_inventory is not None:
            source_inventory["sourceCapture"] = source_capture_inventory
        conn.execute(
            """
            INSERT INTO telemetry_migration_runs (
              migration_run_id, migration_version, release_id,
              mode, status, t0, source_inventory, operator_identity
            ) VALUES (%s,%s,%s,'DUAL_WRITE_SHADOW','RUNNING',%s,%s,%s)
            """,
            (
                run_id,
                MIGRATION_VERSION,
                release_id.strip(),
                t0,
                Jsonb(source_inventory),
                operator_identity,
            ),
        )
    return {
        "migrationRunId": str(run_id),
        "t0": t0.isoformat(),
        "mode": "DUAL_WRITE_SHADOW",
        "sourceInventory": source_inventory,
    }


def get_run(conn, run_id, lock=False):
    suffix = " FOR UPDATE" if lock else ""
    row = conn.execute(
        f"""
        SELECT migration_run_id, migration_version, release_id, mode, status,
          t0, source_inventory, cursors, counters, errors, report,
          operator_identity, started_at, completed_at, updated_at
        FROM telemetry_migration_runs
        WHERE migration_run_id = %s{suffix}
        """,
        (run_id,),
    ).fetchone()
    if not row:
        raise ValueError("migration run not found")
    return {
        "migrationRunId": str(row[0]),
        "migrationVersion": row[1],
        "releaseId": row[2],
        "mode": row[3],
        "status": row[4],
        "t0": row[5],
        "sourceInventory": row[6] or {},
        "cursors": row[7] or {},
        "counters": row[8] or {},
        "errors": row[9] or [],
        "report": row[10] or {},
        "operatorIdentity": row[11],
        "startedAt": row[12],
        "completedAt": row[13],
        "updatedAt": row[14],
    }


def _certified_energy_state(conn, identity):
    row = conn.execute(
        """
        SELECT baseline_status, energy_lifetime_kwh
        FROM telemetry_energy_state
        WHERE energy_identity_id = %s
        """,
        (identity,),
    ).fetchone()
    return bool(row and row[0] == "CERTIFIED" and row[1] is not None)


def _remove_untrusted_energy(sample, conn):
    clone = json.loads(json.dumps(sample))
    if clone.get("targetType") == "EQUIPMENT":
        if not _certified_energy_state(conn, clone.get("targetId")):
            reported = clone.get("reported")
            if isinstance(reported, dict):
                reported.pop("energyKwh", None)

    readings = clone.get("breakerReadings")
    if isinstance(readings, list):
        for reading in readings:
            if not isinstance(reading, dict):
                continue
            if _certified_energy_state(conn, reading.get("breakerId")):
                continue
            metrics = reading.get("metrics")
            if isinstance(metrics, dict):
                metrics.pop("energyKwh", None)
    return clone


def _legacy_delta_between(conn, identity, source, start, end, max_gap_seconds=120):
    if start is None or end <= start:
        return 0.0
    row = conn.execute(
        """
        WITH ordered AS (
          SELECT received_at,
            COALESCE(power_w, ABS(voltage_v * current_a)) AS power_w,
            current_calibration_version AS calibration_version,
            LAG(received_at) OVER (
              ORDER BY received_at, observed_at, raw_point_id
            ) AS previous_at,
            LAG(COALESCE(power_w, ABS(voltage_v * current_a))) OVER (
              ORDER BY received_at, observed_at, raw_point_id
            ) AS previous_power_w,
            LAG(current_calibration_version) OVER (
              ORDER BY received_at, observed_at, raw_point_id
            ) AS previous_calibration_version
          FROM telemetry_samples
          WHERE breaker_id = %s
            AND source_identity = %s
            AND received_at < %s
        )
        SELECT COALESCE(SUM(
          ((ABS(previous_power_w) + ABS(power_w)) / 2.0)
          * EXTRACT(EPOCH FROM (received_at - previous_at))
          / 3600000.0
        ), 0)
        FROM ordered
        WHERE received_at > %s
          AND previous_at IS NOT NULL
          AND power_w IS NOT NULL
          AND previous_power_w IS NOT NULL
          AND received_at > previous_at
          AND EXTRACT(EPOCH FROM (received_at - previous_at)) <= %s
          AND calibration_version IS NOT DISTINCT FROM previous_calibration_version
        """,
        (identity, source, end, start, max_gap_seconds),
    ).fetchone()
    return float(row[0] or 0.0)


def seed_energy_baselines(dsn, run_id):
    with psycopg.connect(dsn) as conn:
        run = get_run(conn, run_id, lock=True)
        if run["status"] != "RUNNING":
            raise MigrationConflict("MIGRATION_NOT_RUNNING")
        t0 = run["t0"]
        identities = conn.execute(
            """
            SELECT DISTINCT breaker_id, source_identity
            FROM telemetry_samples
            WHERE breaker_id IS NOT NULL
              AND source_identity IS NOT NULL
              AND received_at < %s
            ORDER BY source_identity, breaker_id
            """,
            (t0,),
        ).fetchall()

        certified = 0
        reconciliation_required = 0
        for identity, source in identities:
            candidate = legacy_energy_baseline_before(conn, identity, source, t0)
            state = conn.execute(
                """
                SELECT baseline_status, energy_lifetime_kwh, pending_energy_kwh,
                  last_integration_at, last_observed_at, last_received_at,
                  last_power_w, calibration_version
                FROM telemetry_energy_state
                WHERE energy_identity_id = %s
                FOR UPDATE
                """,
                (identity,),
            ).fetchone()

            if candidate is not None:
                pending = float(state[2]) if state else 0.0
                baseline = float(candidate["energyKwh"])
                tail_delta = _legacy_delta_between(
                    conn,
                    identity,
                    source,
                    candidate["receivedAt"],
                    t0,
                    120,
                )
                baseline_at_t0 = baseline + tail_delta
                promoted = baseline_at_t0 + pending
                if state:
                    # Preserve native post-T0 progression/anchor if it already exists.
                    conn.execute(
                        """
                        UPDATE telemetry_energy_state
                        SET baseline_status = 'CERTIFIED',
                          source_identity = COALESCE(source_identity, %s),
                          energy_lifetime_kwh = %s,
                          pending_energy_kwh = 0,
                          last_integration_at = COALESCE(last_integration_at, %s),
                          last_observed_at = COALESCE(last_observed_at, %s),
                          last_received_at = COALESCE(last_received_at, %s),
                          last_power_w = COALESCE(last_power_w, %s),
                          quality = CASE
                            WHEN last_integration_at IS NULL THEN 'PARTIAL'
                            ELSE quality
                          END,
                          calibration_version = COALESCE(calibration_version, %s),
                          updated_at = NOW()
                        WHERE energy_identity_id = %s
                        """,
                        (
                            source,
                            promoted,
                            candidate["receivedAt"],
                            candidate["observedAt"],
                            candidate["receivedAt"],
                            candidate["powerW"],
                            candidate["calibrationVersion"],
                            identity,
                        ),
                    )
                else:
                    conn.execute(
                        """
                        INSERT INTO telemetry_energy_state (
                          energy_identity_id, baseline_status, source_identity,
                          last_integration_at, last_observed_at, last_received_at,
                          last_power_w, energy_lifetime_kwh,
                          pending_energy_kwh, quality, calibration_version
                        ) VALUES (
                          %s,'CERTIFIED',%s,%s,%s,%s,%s,%s,0,'PARTIAL',%s
                        )
                        """,
                        (
                            identity,
                            source,
                            candidate["receivedAt"],
                            candidate["observedAt"],
                            candidate["receivedAt"],
                            candidate["powerW"],
                            promoted,
                            candidate["calibrationVersion"],
                        ),
                    )
                certified += 1
                conn.execute(
                    """
                    INSERT INTO telemetry_reconciliation_log (
                      reconciliation_id, migration_run_id, energy_identity_id,
                      source_identity, range_end, classification, status,
                      after_state, evidence, reason, actor
                    ) VALUES (
                      %s,%s,%s,%s,%s,'LEGACY_DERIVED_BASELINE','APPLIED',
                      %s,%s,%s,%s
                    )
                    ON CONFLICT (
                      migration_run_id, energy_identity_id, source_identity, classification
                    ) DO UPDATE SET
                      status = EXCLUDED.status,
                      after_state = EXCLUDED.after_state,
                      evidence = EXCLUDED.evidence,
                      reason = EXCLUDED.reason,
                      actor = EXCLUDED.actor,
                      applied_at = NOW()
                    """,
                    (
                        uuid.uuid4(),
                        run_id,
                        identity,
                        source,
                        t0,
                        Jsonb({"energyLifetimeKwh": promoted}),
                        Jsonb(
                            {
                                "tier": "B",
                                "formula": "TRAPEZOIDAL_DC_POWER",
                                "baselineAt": candidate["receivedAt"].isoformat()
                                if candidate["receivedAt"]
                                else None,
                                "baselineCandidateKwh": baseline,
                                "legacyTailToT0Kwh": tail_delta,
                                "baselineAtT0Kwh": baseline_at_t0,
                                "postT0PendingAddedKwh": pending,
                            }
                        ),
                        "Explicit Site Mapper-derived legacy lifetime promoted at T0.",
                        run["operatorIdentity"],
                    ),
                )
            else:
                if state:
                    conn.execute(
                        """
                        UPDATE telemetry_energy_state
                        SET baseline_status = 'RECONCILIATION_REQUIRED',
                          energy_lifetime_kwh = NULL,
                          quality = 'RECONCILIATION_REQUIRED',
                          updated_at = NOW()
                        WHERE energy_identity_id = %s
                          AND baseline_status <> 'CERTIFIED'
                        """,
                        (identity,),
                    )
                else:
                    conn.execute(
                        """
                        INSERT INTO telemetry_energy_state (
                          energy_identity_id, baseline_status, source_identity,
                          energy_lifetime_kwh, quality
                        ) VALUES (
                          %s,'RECONCILIATION_REQUIRED',%s,NULL,'RECONCILIATION_REQUIRED'
                        )
                        """,
                        (identity, source),
                    )
                reconciliation_required += 1
                conn.execute(
                    """
                    INSERT INTO telemetry_reconciliation_log (
                      reconciliation_id, migration_run_id, energy_identity_id,
                      source_identity, range_end, classification, status,
                      evidence, reason, actor
                    ) VALUES (
                      %s,%s,%s,%s,%s,'INSUFFICIENT_ENERGY_PROVENANCE','OPEN',
                      %s,%s,%s
                    )
                    ON CONFLICT (
                      migration_run_id, energy_identity_id, source_identity, classification
                    ) DO UPDATE SET
                      status = EXCLUDED.status,
                      evidence = EXCLUDED.evidence,
                      reason = EXCLUDED.reason,
                      actor = EXCLUDED.actor
                    """,
                    (
                        uuid.uuid4(),
                        run_id,
                        identity,
                        source,
                        t0,
                        Jsonb({"tier": "D"}),
                        "No explicit derived lifetime evidence exists before T0; numeric energy alone is not authority.",
                        run["operatorIdentity"],
                    ),
                )

        counters = dict(run["counters"])
        counters["energyBaselinesCertified"] = certified
        counters["energyBaselinesReconciliationRequired"] = reconciliation_required
        conn.execute(
            """
            UPDATE telemetry_migration_runs
            SET counters = %s, updated_at = NOW()
            WHERE migration_run_id = %s
            """,
            (Jsonb(counters), run_id),
        )
    return {
        "certified": certified,
        "reconciliationRequired": reconciliation_required,
    }


def seed_current_state(dsn, run_id):
    with psycopg.connect(dsn) as conn:
        run = get_run(conn, run_id, lock=True)
        if run["status"] != "RUNNING":
            raise MigrationConflict("MIGRATION_NOT_RUNNING")
        rows = conn.execute(
            """
            SELECT DISTINCT ON (
              target_id, target_type, source_identity, binding_id
            ) sample
            FROM telemetry_entity_samples
            WHERE received_at < %s
            ORDER BY
              target_id, target_type, source_identity, binding_id,
              received_at DESC
            """,
            (run["t0"],),
        ).fetchall()

        seeded = 0
        for (sample,) in rows:
            if not isinstance(sample, dict):
                continue
            upsert_current_state(conn, _remove_untrusted_energy(sample, conn))
            seeded += 1

        counters = dict(run["counters"])
        counters["currentStateSeeded"] = seeded
        conn.execute(
            """
            UPDATE telemetry_migration_runs
            SET counters = %s, updated_at = NOW()
            WHERE migration_run_id = %s
            """,
            (Jsonb(counters), run_id),
        )
    return {"seeded": seeded}


def _range_energy_reconciled(conn, start, end):
    unresolved = int(
        conn.execute(
            """
            SELECT count(DISTINCT s.breaker_id)
            FROM telemetry_samples s
            LEFT JOIN telemetry_energy_state e
              ON e.energy_identity_id = s.breaker_id
            WHERE s.received_at >= %s AND s.received_at < %s
              AND s.breaker_id IS NOT NULL
              AND (
                e.energy_identity_id IS NULL
                OR e.baseline_status <> 'CERTIFIED'
                OR e.energy_lifetime_kwh IS NULL
              )
            """,
            (start, end),
        ).fetchone()[0]
    )
    # Legacy raw without P1 interval ledger cannot yet certify period Energy.
    missing_interval_evidence = int(
        conn.execute(
            """
            SELECT count(DISTINCT s.breaker_id)
            FROM telemetry_samples s
            WHERE s.received_at >= %s AND s.received_at < %s
              AND s.breaker_id IS NOT NULL
              AND NOT EXISTS (
                SELECT 1
                FROM telemetry_energy_events e
                WHERE e.energy_identity_id = s.breaker_id
                  AND e.source_identity = s.source_identity
                  AND e.integration_at >= %s AND e.integration_at < %s
              )
            """,
            (start, end, start, end),
        ).fetchone()[0]
    )
    return unresolved == 0 and missing_interval_evidence == 0, {
        "unresolvedEnergyIdentities": unresolved,
        "missingIntervalEvidenceIdentities": missing_interval_evidence,
    }


def backfill_hourly(dsn, run_id, start, end, chunk_hours=24):
    start = _utc(start)
    end = _utc(end)
    if not isinstance(chunk_hours, int) or not (1 <= chunk_hours <= 168):
        raise ValueError("invalid chunk_hours")

    with psycopg.connect(dsn) as conn:
        run = get_run(conn, run_id)
        if run["status"] != "RUNNING":
            raise MigrationConflict("MIGRATION_NOT_RUNNING")
        if end > run["t0"]:
            end = run["t0"]

    cursor = start.replace(minute=0, second=0, microsecond=0)
    written = 0
    ranges = []
    while cursor < end:
        chunk_end = min(end, cursor + timedelta(hours=chunk_hours))
        result = materialize_hourly(dsn, cursor, chunk_end, "OPEN")
        written += int(result["rows"])

        with psycopg.connect(dsn) as conn:
            reconciled, details = _range_energy_reconciled(conn, cursor, chunk_end)
        advance_lifecycle(dsn, "HOURLY", cursor, chunk_end, "FINALIZED")
        state = "RECONCILIATION_REQUIRED"
        if reconciled and result["rows"] > 0:
            advance_lifecycle(dsn, "HOURLY", cursor, chunk_end, "VERIFIED")
            state = "VERIFIED"

        with psycopg.connect(dsn) as conn:
            conn.execute(
                """
                INSERT INTO telemetry_migration_ranges (
                  migration_run_id, dataset, range_start, range_end,
                  state, rows_written, details, updated_at
                ) VALUES (%s,'telemetry_hourly',%s,%s,%s,%s,%s,NOW())
                ON CONFLICT (
                  migration_run_id, dataset, range_start, range_end
                ) DO UPDATE SET
                  state = EXCLUDED.state,
                  rows_written = EXCLUDED.rows_written,
                  details = EXCLUDED.details,
                  updated_at = NOW()
                """,
                (
                    run_id,
                    cursor,
                    chunk_end,
                    state,
                    int(result["rows"]),
                    Jsonb(details),
                ),
            )
        ranges.append(
            {
                "from": cursor.isoformat(),
                "to": chunk_end.isoformat(),
                "state": state,
                **details,
            }
        )
        cursor = chunk_end

    return {"rows": written, "ranges": ranges}


def compose_permanent_tiers(dsn, run_id, start, end):
    start = _utc(start)
    end = _utc(end)
    with psycopg.connect(dsn) as conn:
        run = get_run(conn, run_id)
        if run["status"] != "RUNNING":
            raise MigrationConflict("MIGRATION_NOT_RUNNING")
        if end > run["t0"]:
            end = run["t0"]

    # DAILY consumes only stable hourly rows; MONTHLY consumes stable daily rows.
    daily = materialize_coarse(dsn, "DAILY", start, end, "OPEN")
    if daily["rows"]:
        advance_lifecycle(dsn, "DAILY", start, end, "FINALIZED")
        advance_lifecycle(dsn, "DAILY", start, end, "VERIFIED")

    month_start = start.replace(day=1, hour=0, minute=0, second=0, microsecond=0)
    month_end = end.replace(day=1, hour=0, minute=0, second=0, microsecond=0)
    monthly = {"rows": 0, "from": month_start.isoformat(), "to": month_end.isoformat()}
    if month_end > month_start:
        monthly = materialize_coarse(
            dsn, "MONTHLY", month_start, month_end, "OPEN"
        )
        if monthly["rows"]:
            advance_lifecycle(
                dsn, "MONTHLY", month_start, month_end, "FINALIZED"
            )
            advance_lifecycle(
                dsn, "MONTHLY", month_start, month_end, "VERIFIED"
            )

    return {"daily": daily, "monthly": monthly}


def transition_mode(dsn, run_id, target_mode):
    if target_mode not in MODE_ORDER:
        raise ValueError("invalid migration mode")
    with psycopg.connect(dsn) as conn:
        run = get_run(conn, run_id, lock=True)
        current_index = MODE_ORDER.index(run["mode"])
        target_index = MODE_ORDER.index(target_mode)
        if target_index != current_index + 1:
            raise MigrationConflict("INVALID_MIGRATION_MODE_TRANSITION")

        if target_mode in ("NEW_READ_PRIMARY", "RETENTION_ELIGIBLE"):
            unresolved = int(
                conn.execute(
                    """
                    SELECT count(*)
                    FROM telemetry_energy_state
                    WHERE baseline_status <> 'CERTIFIED'
                       OR energy_lifetime_kwh IS NULL
                    """
                ).fetchone()[0]
            )
            if unresolved:
                raise MigrationConflict("ENERGY_RECONCILIATION_REQUIRED")

        if target_mode == "RETENTION_ELIGIBLE":
            not_verified = int(
                conn.execute(
                    """
                    SELECT count(*)
                    FROM telemetry_migration_ranges
                    WHERE migration_run_id = %s
                      AND dataset = 'telemetry_hourly'
                      AND state NOT IN ('VERIFIED','FROZEN')
                    """,
                    (run_id,),
                ).fetchone()[0]
            )
            if not_verified:
                raise MigrationConflict("HOURLY_HISTORY_NOT_VERIFIED")

        conn.execute(
            """
            UPDATE telemetry_migration_runs
            SET mode = %s, updated_at = NOW()
            WHERE migration_run_id = %s
            """,
            (target_mode, run_id),
        )
    return {"migrationRunId": str(run_id), "mode": target_mode}


def complete_run(dsn, run_id):
    with psycopg.connect(dsn) as conn:
        run = get_run(conn, run_id, lock=True)
        if run["mode"] != "RETENTION_ELIGIBLE":
            raise MigrationConflict("MIGRATION_NOT_RETENTION_ELIGIBLE")
        ranges = conn.execute(
            """
            SELECT dataset, range_start, range_end, state, rows_scanned,
              rows_written, details
            FROM telemetry_migration_ranges
            WHERE migration_run_id = %s
            ORDER BY dataset, range_start
            """,
            (run_id,),
        ).fetchall()
        reconciliation = conn.execute(
            """
            SELECT classification, status, count(*)
            FROM telemetry_reconciliation_log
            WHERE migration_run_id = %s
            GROUP BY classification, status
            ORDER BY classification, status
            """,
            (run_id,),
        ).fetchall()
        report = {
            "migrationRunId": str(run_id),
            "t0": run["t0"].isoformat(),
            "sourceInventory": run["sourceInventory"],
            "counters": run["counters"],
            "ranges": [
                {
                    "dataset": row[0],
                    "from": row[1].isoformat(),
                    "to": row[2].isoformat(),
                    "state": row[3],
                    "rowsScanned": int(row[4]),
                    "rowsWritten": int(row[5]),
                    "details": row[6] or {},
                }
                for row in ranges
            ],
            "reconciliation": [
                {
                    "classification": row[0],
                    "status": row[1],
                    "count": int(row[2]),
                }
                for row in reconciliation
            ],
            "rawDeleted": False,
        }
        conn.execute(
            """
            UPDATE telemetry_migration_runs
            SET status = 'COMPLETED', completed_at = NOW(),
              report = %s, updated_at = NOW()
            WHERE migration_run_id = %s
            """,
            (Jsonb(report), run_id),
        )
    return report
