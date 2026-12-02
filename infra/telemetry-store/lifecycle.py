import hashlib
import json
import uuid
from datetime import datetime, timezone

import psycopg
from psycopg.types.json import Jsonb


UTC = timezone.utc
EXPECTED_TIMESCALE_VERSION = "2.32.2"
REFRESH_STRATEGY = "IMMUTABLE_P3_TABLES_NO_CAGG_REFRESH"


class LifecycleConflict(Exception):
    pass


def canonical_json(value):
    return json.dumps(
        value,
        sort_keys=True,
        separators=(",", ":"),
        default=str,
    )


def _coverage(rows, start, end):
    cursor = start
    for left, right in sorted(rows, key=lambda row: row[0]):
        if right <= cursor:
            continue
        if left > cursor:
            return False
        cursor = max(cursor, right)
        if cursor >= end:
            return True
    return False


def _view_rows(conn, sql):
    return [row[0] for row in conn.execute(sql).fetchall()]


def policy_snapshot(conn):
    timescale_version = conn.execute(
        "SELECT extversion FROM pg_extension WHERE extname='timescaledb'"
    ).fetchone()
    postgres_version = conn.execute("SHOW server_version").fetchone()[0]
    if not timescale_version:
        raise LifecycleConflict("TIMESCALE_EXTENSION_MISSING")

    continuous_aggregates = _view_rows(
        conn,
        """
        SELECT to_jsonb(c)::text
        FROM timescaledb_information.continuous_aggregates AS c
        ORDER BY to_jsonb(c)::text
        """,
    )
    jobs = _view_rows(
        conn,
        """
        SELECT to_jsonb(j)::text
        FROM timescaledb_information.jobs AS j
        ORDER BY job_id
        """,
    )
    job_stats = _view_rows(
        conn,
        """
        SELECT to_jsonb(s)::text
        FROM timescaledb_information.job_stats AS s
        ORDER BY job_id
        """,
    )
    dimensions = _view_rows(
        conn,
        """
        SELECT to_jsonb(d)::text
        FROM timescaledb_information.dimensions AS d
        WHERE hypertable_schema='public'
          AND hypertable_name IN (
            'telemetry_samples',
            'telemetry_entity_samples',
            'industrial_observations'
          )
        ORDER BY hypertable_name, dimension_number
        """,
    )

    snapshot = {
        "timescaleVersion": timescale_version[0],
        "postgresVersion": postgres_version,
        "continuousAggregates": continuous_aggregates,
        "jobs": jobs,
        "jobStats": job_stats,
        "dimensions": dimensions,
        "refreshStrategy": REFRESH_STRATEGY,
    }
    policy_material = {
        key: snapshot[key]
        for key in (
            "timescaleVersion",
            "postgresVersion",
            "continuousAggregates",
            "jobs",
            "dimensions",
            "refreshStrategy",
        )
    }
    fingerprint = hashlib.sha256(
        canonical_json(policy_material).encode()
    ).hexdigest()
    return snapshot, fingerprint


def raw_retention_violations(snapshot):
    violations = []
    for raw_job in snapshot.get("jobs", []):
        lowered = raw_job.lower()
        if "retention" not in lowered:
            continue
        for dataset in (
            "telemetry_samples",
            "telemetry_entity_samples",
            "industrial_observations",
        ):
            if dataset in lowered:
                violations.append(
                    {
                        "code": "INDEPENDENT_TIMESCALE_RETENTION_POLICY",
                        "dataset": dataset,
                        "job": raw_job,
                    }
                )
    return violations


def _p5_frozen(conn, start, end):
    rows = conn.execute(
        """
        SELECT migration_run_id, range_start, range_end
        FROM telemetry_migration_ranges
        WHERE dataset='telemetry_hourly'
          AND state='FROZEN'
          AND range_start < %s AND range_end > %s
        ORDER BY range_start
        """,
        (end, start),
    ).fetchall()
    if not _coverage([(row[1], row[2]) for row in rows], start, end):
        raise LifecycleConflict("P5_RANGE_NOT_FROZEN")
    run_ids = {row[0] for row in rows}
    if len(run_ids) != 1:
        raise LifecycleConflict("P5_RANGE_AMBIGUOUS_RUN")
    return next(iter(run_ids))


def _p3_frozen(conn, start, end):
    rows = conn.execute(
        """
        SELECT range_start, range_end, revision
        FROM telemetry_history_coverage
        WHERE dataset='telemetry'
          AND resolution='HOURLY'
          AND lifecycle='FROZEN'
          AND range_start < %s AND range_end > %s
        ORDER BY range_start
        """,
        (end, start),
    ).fetchall()
    if not _coverage([(row[0], row[1]) for row in rows], start, end):
        raise LifecycleConflict("P3_RANGE_NOT_FROZEN")
    return rows


def _freeze_digest(conn, start, end):
    digest = hashlib.sha256()
    rows = conn.execute(
        """
        SELECT bucket_start, bucket_end, energy_identity_id, provenance_key,
          source_identity, device_id, shelf_id, frame_id, panel_id,
          raw_point_id, calibration_version, authority_version, epoch_id,
          voltage_stats, current_stats, power_stats, energy_stats,
          observation_count, quality_counts, schema_version, revision, lifecycle
        FROM telemetry_rollup_hourly
        WHERE bucket_start < %s AND bucket_end > %s
          AND lifecycle='FROZEN'
        ORDER BY bucket_start, energy_identity_id, provenance_key
        """,
        (end, start),
    )
    count = 0
    max_revision = 0
    for row in rows:
        digest.update(canonical_json(row).encode())
        count += 1
        max_revision = max(max_revision, int(row[20]))
    if count == 0:
        raise LifecycleConflict("P3_FROZEN_ROWS_MISSING")
    return digest.hexdigest(), count, max_revision


def _raw_watermark(conn, dataset):
    row = conn.execute(
        """
        SELECT available_from, available_to, metadata
        FROM telemetry_dataset_watermark
        WHERE dataset=%s AND resolution='RAW'
        """,
        (dataset,),
    ).fetchone()
    return {
        "availableFrom": row[0].isoformat() if row and row[0] else None,
        "availableTo": row[1].isoformat() if row and row[1] else None,
        "metadata": row[2] if row else {},
    }


def _policy(conn, dataset):
    row = conn.execute(
        """
        SELECT retention_class, archive_policy, enabled
        FROM telemetry_retention_policy
        WHERE dataset=%s
        """,
        (dataset,),
    ).fetchone()
    if not row:
        raise LifecycleConflict("RETENTION_POLICY_MISSING")
    return {
        "retentionClass": row[0],
        "archivePolicy": row[1],
        "enabled": bool(row[2]),
    }


def _event(
    conn,
    lifecycle_range_id,
    dataset,
    start,
    end,
    previous_state,
    new_state,
    rollup_revision,
    raw_watermark,
    verification_ref,
    policy_fingerprint,
    archive_id,
    actor,
    reason,
    error=None,
):
    conn.execute(
        """
        INSERT INTO telemetry_lifecycle_events (
          lifecycle_event_id, lifecycle_range_id, dataset, range_start, range_end,
          previous_state, new_state, rollup_revision, raw_watermark,
          verification_ref, policy_fingerprint, archive_id,
          actor, reason, error
        ) VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)
        """,
        (
            uuid.uuid4(),
            lifecycle_range_id,
            dataset,
            start,
            end,
            previous_state,
            new_state,
            rollup_revision,
            Jsonb(raw_watermark or {}),
            Jsonb(verification_ref or {}),
            policy_fingerprint,
            archive_id,
            actor,
            reason,
            error,
        ),
    )


def freeze_range(dsn, dataset, start, end, actor=None, reason="P8 freeze barrier"):
    if dataset not in ("telemetry_samples", "telemetry_entity_samples"):
        raise ValueError("dataset is not Guardian-managed canonical RAW")
    if end <= start:
        raise ValueError("invalid lifecycle range")

    with psycopg.connect(dsn) as conn:
        chunks = conn.execute(
            """
            SELECT range_start, range_end
            FROM timescaledb_information.chunks
            WHERE hypertable_schema='public'
              AND hypertable_name=%s
              AND range_start < %s AND range_end > %s
            ORDER BY range_start
            """,
            (dataset, end, start),
        ).fetchall()
        if len(chunks) != 1 or chunks[0][0] != start or chunks[0][1] != end:
            raise LifecycleConflict(
                "P8_FREEZE_RANGE_MUST_MATCH_ONE_PHYSICAL_RAW_CHUNK"
            )
        p5_run_id = _p5_frozen(conn, start, end)
        p3_refs = _p3_frozen(conn, start, end)
        freeze_digest, rollup_count, rollup_revision = _freeze_digest(conn, start, end)
        snapshot, fingerprint = policy_snapshot(conn)
        violations = raw_retention_violations(snapshot)
        if violations:
            raise LifecycleConflict("TIMESCALE_RETENTION_POLICY_VIOLATION")
        watermark = _raw_watermark(conn, dataset)

        existing = conn.execute(
            """
            SELECT lifecycle_range_id, state, freeze_digest, policy_fingerprint
            FROM telemetry_lifecycle_ranges
            WHERE dataset=%s AND rollup_resolution='HOURLY'
              AND range_start=%s AND range_end=%s
              AND provenance_family='*' AND revision=1
            FOR UPDATE
            """,
            (dataset, start, end),
        ).fetchone()
        if existing:
            if existing[1] in (
                "FROZEN",
                "ARCHIVE_COMMITTED",
                "RAW_RETIREMENT_READY",
                "RAW_DROPPED",
            ) and existing[2] == freeze_digest:
                return {
                    "lifecycleRangeId": str(existing[0]),
                    "state": existing[1],
                    "freezeDigest": existing[2],
                    "policyFingerprint": existing[3],
                }
            raise LifecycleConflict("LIFECYCLE_RANGE_ALREADY_EXISTS_DIFFERENTLY")

        lifecycle_id = uuid.uuid4()
        verification = {
            "p5MigrationRunId": str(p5_run_id),
            "p3CoverageRanges": len(p3_refs),
            "frozenRollupRows": rollup_count,
            "refreshStrategy": REFRESH_STRATEGY,
            "timescaleVersion": snapshot["timescaleVersion"],
            "postgresVersion": snapshot["postgresVersion"],
        }
        conn.execute(
            """
            INSERT INTO telemetry_lifecycle_ranges (
              lifecycle_range_id, dataset, rollup_resolution,
              range_start, range_end, provenance_family,
              schema_version, revision, state,
              p5_migration_run_id, rollup_revision,
              raw_watermark, freeze_digest, refresh_strategy,
              policy_fingerprint, verification_ref, frozen_at
            ) VALUES (
              %s,%s,'HOURLY',%s,%s,'*',1,1,'FROZEN',
              %s,%s,%s,%s,%s,%s,%s,NOW()
            )
            """,
            (
                lifecycle_id,
                dataset,
                start,
                end,
                p5_run_id,
                rollup_revision,
                Jsonb(watermark),
                freeze_digest,
                REFRESH_STRATEGY,
                fingerprint,
                Jsonb(verification),
            ),
        )
        _event(
            conn,
            lifecycle_id,
            dataset,
            start,
            end,
            "VERIFIED",
            "FROZEN",
            rollup_revision,
            watermark,
            verification,
            fingerprint,
            None,
            actor,
            reason,
        )

    return {
        "lifecycleRangeId": str(lifecycle_id),
        "state": "FROZEN",
        "freezeDigest": freeze_digest,
        "policyFingerprint": fingerprint,
    }


def archive_committed(
    dsn,
    lifecycle_range_id,
    archive_id=None,
    actor=None,
    reason="P7 archive committed",
):
    with psycopg.connect(dsn) as conn:
        row = conn.execute(
            """
            SELECT dataset, range_start, range_end, state, rollup_revision,
              raw_watermark, verification_ref, policy_fingerprint
            FROM telemetry_lifecycle_ranges
            WHERE lifecycle_range_id=%s
            FOR UPDATE
            """,
            (lifecycle_range_id,),
        ).fetchone()
        if not row:
            raise ValueError("lifecycle range not found")
        dataset, start, end, state = row[:4]
        if state == "ARCHIVE_COMMITTED":
            return {"lifecycleRangeId": str(lifecycle_range_id), "state": state}
        if state != "FROZEN":
            raise LifecycleConflict("ARCHIVE_TRANSITION_REQUIRES_FROZEN")

        policy = _policy(conn, dataset)
        selected = None
        if archive_id:
            selected = conn.execute(
                """
                SELECT archive_id
                FROM telemetry_archive_catalog
                WHERE archive_id=%s
                  AND dataset=%s
                  AND range_start <= %s AND range_end >= %s
                  AND state='COMMITTED'
                """,
                (archive_id, dataset, start, end),
            ).fetchone()
        else:
            selected = conn.execute(
                """
                SELECT archive_id
                FROM telemetry_archive_catalog
                WHERE dataset=%s
                  AND range_start <= %s AND range_end >= %s
                  AND state='COMMITTED'
                ORDER BY committed_at DESC
                LIMIT 1
                """,
                (dataset, start, end),
            ).fetchone()

        if not selected:
            if policy["archivePolicy"] == "REQUIRED":
                raise LifecycleConflict("REQUIRED_ARCHIVE_NOT_COMMITTED")
            raise LifecycleConflict("ARCHIVE_NOT_COMMITTED")

        selected_id = selected[0]
        conn.execute(
            """
            UPDATE telemetry_lifecycle_ranges
            SET state='ARCHIVE_COMMITTED', archive_id=%s,
              archive_committed_at=NOW(), updated_at=NOW()
            WHERE lifecycle_range_id=%s
            """,
            (selected_id, lifecycle_range_id),
        )
        _event(
            conn,
            lifecycle_range_id,
            dataset,
            start,
            end,
            state,
            "ARCHIVE_COMMITTED",
            row[4],
            row[5],
            row[6],
            row[7],
            selected_id,
            actor,
            reason,
        )

    return {
        "lifecycleRangeId": str(lifecycle_range_id),
        "state": "ARCHIVE_COMMITTED",
        "archiveId": str(selected_id),
    }


def _chunk_overlap(conn, dataset, start, end):
    return int(
        conn.execute(
            """
            SELECT count(*)
            FROM timescaledb_information.chunks
            WHERE hypertable_schema='public'
              AND hypertable_name=%s
              AND range_start < %s AND range_end > %s
            """,
            (dataset, end, start),
        ).fetchone()[0]
    )


def audit_safety(
    dsn,
    storage_domain="timescale-primary",
    expected_timescale_version=EXPECTED_TIMESCALE_VERSION,
):
    diagnostics = {
        "violations": [],
        "refreshStrategy": REFRESH_STRATEGY,
    }
    with psycopg.connect(dsn) as conn:
        try:
            snapshot, fingerprint = policy_snapshot(conn)
            diagnostics["policyFingerprint"] = fingerprint
            diagnostics["timescaleVersion"] = snapshot["timescaleVersion"]
            diagnostics["postgresVersion"] = snapshot["postgresVersion"]
            diagnostics["violations"].extend(raw_retention_violations(snapshot))

            if snapshot["timescaleVersion"] != expected_timescale_version:
                diagnostics["violations"].append(
                    {
                        "code": "TIMESCALE_VERSION_MISMATCH",
                        "expected": expected_timescale_version,
                        "actual": snapshot["timescaleVersion"],
                    }
                )

            rows = conn.execute(
                """
                SELECT lifecycle_range_id, dataset, range_start, range_end,
                  state, policy_fingerprint, freeze_digest
                FROM telemetry_lifecycle_ranges
                WHERE state IN (
                  'FROZEN','ARCHIVE_COMMITTED',
                  'RAW_RETIREMENT_READY','RAW_DROPPED'
                )
                ORDER BY dataset, range_start
                """
            ).fetchall()
            for lifecycle_id, dataset, start, end, state, stored_fp, freeze_digest in rows:
                if stored_fp != fingerprint:
                    diagnostics["violations"].append(
                        {
                            "code": "POLICY_FINGERPRINT_DRIFT",
                            "lifecycleRangeId": str(lifecycle_id),
                            "state": state,
                        }
                    )
                try:
                    current_digest, _, _ = _freeze_digest(conn, start, end)
                    if current_digest != freeze_digest:
                        diagnostics["violations"].append(
                            {
                                "code": "FROZEN_ROLLUP_DIGEST_DRIFT",
                                "lifecycleRangeId": str(lifecycle_id),
                            }
                        )
                except LifecycleConflict as error:
                    diagnostics["violations"].append(
                        {
                            "code": str(error),
                            "lifecycleRangeId": str(lifecycle_id),
                        }
                    )

                chunks = _chunk_overlap(conn, dataset, start, end)
                if state == "RAW_DROPPED" and chunks:
                    diagnostics["violations"].append(
                        {
                            "code": "RESTORED_RAW_PRESENT",
                            "lifecycleRangeId": str(lifecycle_id),
                            "chunkCount": chunks,
                        }
                    )
                if state == "RAW_RETIREMENT_READY" and chunks == 0:
                    diagnostics["violations"].append(
                        {
                            "code": "UNAUDITED_RAW_DROP",
                            "lifecycleRangeId": str(lifecycle_id),
                        }
                    )

            restore_required = any(
                item["code"] in ("RESTORED_RAW_PRESENT", "UNAUDITED_RAW_DROP")
                for item in diagnostics["violations"]
            )
            status = "HEALTHY" if not diagnostics["violations"] else (
                "BLOCKED" if restore_required else "DEGRADED"
            )

            conn.execute(
                """
                INSERT INTO telemetry_lifecycle_safety (
                  storage_domain, status, expected_timescale_version,
                  actual_timescale_version, postgres_version,
                  policy_fingerprint, diagnostics,
                  restore_reconciliation_required, last_audit_at, updated_at
                ) VALUES (%s,%s,%s,%s,%s,%s,%s,%s,NOW(),NOW())
                ON CONFLICT (storage_domain)
                DO UPDATE SET
                  status=EXCLUDED.status,
                  expected_timescale_version=EXCLUDED.expected_timescale_version,
                  actual_timescale_version=EXCLUDED.actual_timescale_version,
                  postgres_version=EXCLUDED.postgres_version,
                  policy_fingerprint=EXCLUDED.policy_fingerprint,
                  diagnostics=EXCLUDED.diagnostics,
                  restore_reconciliation_required=EXCLUDED.restore_reconciliation_required,
                  last_audit_at=NOW(),
                  updated_at=NOW()
                """,
                (
                    storage_domain,
                    status,
                    expected_timescale_version,
                    snapshot["timescaleVersion"],
                    snapshot["postgresVersion"],
                    fingerprint,
                    Jsonb(diagnostics),
                    restore_required,
                ),
            )
            if status != "HEALTHY":
                conn.execute(
                    """
                    UPDATE telemetry_guardian_runtime_state
                    SET effective_mode='OBSERVE',
                      pressure_state='PAUSED',
                      paused_reason=%s,
                      last_error=%s,
                      updated_at=NOW()
                    WHERE storage_domain=%s
                    """,
                    (
                        "P8_LIFECYCLE_SAFETY_" + status,
                        canonical_json(diagnostics["violations"]),
                        storage_domain,
                    ),
                )
        except Exception as error:
            diagnostics["violations"].append(
                {"code": "LIFECYCLE_AUDIT_FAILED", "error": str(error)}
            )
            conn.execute(
                """
                INSERT INTO telemetry_lifecycle_safety (
                  storage_domain, status, expected_timescale_version,
                  diagnostics, restore_reconciliation_required,
                  last_audit_at, updated_at
                ) VALUES (%s,'BLOCKED',%s,%s,TRUE,NOW(),NOW())
                ON CONFLICT (storage_domain)
                DO UPDATE SET status='BLOCKED',
                  expected_timescale_version=EXCLUDED.expected_timescale_version,
                  diagnostics=EXCLUDED.diagnostics,
                  restore_reconciliation_required=TRUE,
                  last_audit_at=NOW(),
                  updated_at=NOW()
                """,
                (
                    storage_domain,
                    expected_timescale_version,
                    Jsonb(diagnostics),
                ),
            )
            conn.execute(
                """
                UPDATE telemetry_guardian_runtime_state
                SET effective_mode='OBSERVE',
                  pressure_state='PAUSED',
                  paused_reason='P8_LIFECYCLE_AUDIT_FAILED',
                  last_error=%s,
                  updated_at=NOW()
                WHERE storage_domain=%s
                """,
                (str(error), storage_domain),
            )
            return {
                "status": "BLOCKED",
                "storageDomain": storage_domain,
                "diagnostics": diagnostics,
            }

    return {
        "status": status,
        "storageDomain": storage_domain,
        "policyFingerprint": diagnostics.get("policyFingerprint"),
        "diagnostics": diagnostics,
    }


def mark_retirement_ready(
    dsn,
    lifecycle_range_id,
    storage_domain="timescale-primary",
    actor=None,
    reason="P8 retirement readiness certified",
):
    audit = audit_safety(dsn, storage_domain)
    if audit["status"] != "HEALTHY":
        raise LifecycleConflict("LIFECYCLE_SAFETY_NOT_HEALTHY")

    with psycopg.connect(dsn) as conn:
        row = conn.execute(
            """
            SELECT dataset, range_start, range_end, state, rollup_revision,
              raw_watermark, verification_ref, policy_fingerprint, archive_id,
              refresh_strategy
            FROM telemetry_lifecycle_ranges
            WHERE lifecycle_range_id=%s
            FOR UPDATE
            """,
            (lifecycle_range_id,),
        ).fetchone()
        if not row:
            raise ValueError("lifecycle range not found")
        dataset, start, end, state = row[:4]
        policy = _policy(conn, dataset)
        required_state = (
            "ARCHIVE_COMMITTED"
            if policy["archivePolicy"] == "REQUIRED"
            or policy["retentionClass"] == "RAW_ARCHIVE_REQUIRED"
            else "FROZEN"
        )
        if state == "RAW_RETIREMENT_READY":
            return {
                "lifecycleRangeId": str(lifecycle_range_id),
                "state": state,
            }
        if state != required_state:
            raise LifecycleConflict(
                f"RETIREMENT_READY_REQUIRES_{required_state}"
            )
        if row[9] != REFRESH_STRATEGY:
            raise LifecycleConflict("REFRESH_EXCLUSION_NOT_CERTIFIED")
        safety = conn.execute(
            """
            SELECT status, policy_fingerprint
            FROM telemetry_lifecycle_safety
            WHERE storage_domain=%s
            """,
            (storage_domain,),
        ).fetchone()
        if not safety or safety[0] != "HEALTHY" or safety[1] != row[7]:
            raise LifecycleConflict("POLICY_FINGERPRINT_NOT_CERTIFIED")

        if _chunk_overlap(conn, dataset, start, end) == 0:
            raise LifecycleConflict("RAW_CHUNK_MISSING_BEFORE_READY")

        if conn.execute(
            "SELECT count(*) FROM telemetry_reconciliation_log WHERE status='OPEN'"
        ).fetchone()[0]:
            raise LifecycleConflict("OPEN_RECONCILIATION")

        conn.execute(
            """
            UPDATE telemetry_lifecycle_ranges
            SET state='RAW_RETIREMENT_READY',
              retirement_ready_at=NOW(),
              updated_at=NOW()
            WHERE lifecycle_range_id=%s
            """,
            (lifecycle_range_id,),
        )
        _event(
            conn,
            lifecycle_range_id,
            dataset,
            start,
            end,
            state,
            "RAW_RETIREMENT_READY",
            row[4],
            row[5],
            row[6],
            row[7],
            row[8],
            actor,
            reason,
        )

    return {
        "lifecycleRangeId": str(lifecycle_range_id),
        "state": "RAW_RETIREMENT_READY",
        "policyFingerprint": row[7],
    }
