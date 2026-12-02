import hashlib
import json
import math
import os
import time
import uuid
from datetime import datetime, timedelta, timezone
from urllib.parse import urlencode
from urllib.request import Request, urlopen

import psycopg
from psycopg.types.json import Jsonb
from pymongo import MongoClient
from capacity import CapacityError, observe_if_due


UTC = timezone.utc
GUARDIAN_VERSION = "p6-v1"
LOCK_KEY = 0x534D4755  # "SMGU"
RAW_DATASETS = {"telemetry_samples", "telemetry_entity_samples"}


class GuardianBlocked(Exception):
    pass


def utcnow():
    return datetime.now(UTC)


def env_required(name):
    value = os.getenv(name, "").strip()
    if not value:
        raise RuntimeError(f"{name} is required")
    return value


def filesystem_snapshot(path):
    stat = os.statvfs(path)
    total = stat.f_blocks * stat.f_frsize
    free = stat.f_bfree * stat.f_frsize
    available = stat.f_bavail * stat.f_frsize
    used = max(0, total - free)
    used_percent = 0.0 if total <= 0 else used * 100.0 / total
    return {
        "path": path,
        "totalBytes": int(total),
        "usedBytes": int(used),
        "freeBytes": int(free),
        "availableBytes": int(available),
        "usedPercent": used_percent,
        "measuredAt": utcnow().isoformat(),
    }


def _validated_profile(row):
    if not row:
        return None
    (
        profile_id,
        status,
        fs_capacity,
        raw_window,
        thresholds,
        measurements,
    ) = row
    if status != "APPROVED":
        return None
    thresholds = thresholds or {}
    required = (
        "lowWaterPercent",
        "highWaterPercent",
        "emergencyWaterPercent",
        "targetFreeBytes",
        "minFreeBytes",
        "emergencyMinFreeBytes",
        "maxChunksPerCycle",
        "maxReclaimBytesPerCycle",
        "checkIntervalSeconds",
        "allowEmergencyRawWindowBreach",
    )
    missing = [key for key in required if key not in thresholds]
    if missing:
        raise GuardianBlocked("CAPACITY_PROFILE_INCOMPLETE:" + ",".join(missing))
    low = float(thresholds["lowWaterPercent"])
    high = float(thresholds["highWaterPercent"])
    emergency = float(thresholds["emergencyWaterPercent"])
    target = int(thresholds["targetFreeBytes"])
    minimum = int(thresholds["minFreeBytes"])
    emergency_min = int(thresholds["emergencyMinFreeBytes"])
    if not (0 <= low < high < emergency < 100):
        raise GuardianBlocked("CAPACITY_PERCENT_ORDER_INVALID")
    if not (target > minimum > emergency_min >= 0):
        raise GuardianBlocked("CAPACITY_FREE_RESERVE_ORDER_INVALID")
    return {
        "capacityProfileId": str(profile_id),
        "filesystemCapacityBytes": int(fs_capacity),
        "minimumRawWindowSeconds": int(raw_window),
        "thresholds": {
            **thresholds,
            "lowWaterPercent": low,
            "highWaterPercent": high,
            "emergencyWaterPercent": emergency,
            "targetFreeBytes": target,
            "minFreeBytes": minimum,
            "emergencyMinFreeBytes": emergency_min,
            "maxChunksPerCycle": max(1, int(thresholds["maxChunksPerCycle"])),
            "maxReclaimBytesPerCycle": max(
                1, int(thresholds["maxReclaimBytesPerCycle"])
            ),
            "checkIntervalSeconds": max(
                1, int(thresholds["checkIntervalSeconds"])
            ),
            "allowEmergencyRawWindowBreach": bool(
                thresholds["allowEmergencyRawWindowBreach"]
            ),
        },
        "measurements": measurements or {},
    }


def load_profile(conn, storage_domain):
    row = conn.execute(
        """
        SELECT capacity_profile_id, status, filesystem_capacity_bytes,
          minimum_raw_window_seconds, thresholds, measurements
        FROM telemetry_capacity_profiles
        WHERE storage_domain = %s AND status = 'APPROVED'
        ORDER BY approved_at DESC NULLS LAST, created_at DESC
        LIMIT 1
        """,
        (storage_domain,),
    ).fetchone()
    return _validated_profile(row)


def load_authorization(conn, storage_domain, profile_id):
    row = conn.execute(
        """
        SELECT authorization_id, acceptance_run_id, dataset_allowlist, evidence,
          authorized_by, authorized_at
        FROM telemetry_guardian_authorizations
        WHERE storage_domain = %s
          AND capacity_profile_id = %s
          AND active = TRUE
        ORDER BY authorized_at DESC
        LIMIT 1
        """,
        (storage_domain, profile_id),
    ).fetchone()
    if not row:
        return None
    evidence = row[3] or {}
    required_true = (
        "p1Certified",
        "p2Certified",
        "p3Certified",
        "p4Certified",
        "p5Certified",
        "p6Certified",
        "p7ArchiveCertified",
        "p8LifecycleCertified",
        "p9WireCertified",
        "p10CapacityCertified",
        "qdfContractsCertified",
        "goldenPathCertified",
        "uiHierarchyCertified",
        "failureInjectionCertified",
        "p11Passed",
    )
    if any(evidence.get(key) is not True for key in required_true):
        raise GuardianBlocked("ACTIVE_AUTHORIZATION_EVIDENCE_INCOMPLETE")
    return {
        "authorizationId": str(row[0]),
        "acceptanceRunId": row[1],
        "datasetAllowlist": row[2] or [],
        "evidence": evidence,
        "authorizedBy": row[4],
        "authorizedAt": row[5].isoformat() if row[5] else None,
    }


def _pressure(snapshot, profile, previous_state=None):
    if profile is None:
        return "UNCONFIGURED"
    t = profile["thresholds"]
    used = float(snapshot["usedPercent"])
    available = int(snapshot["availableBytes"])
    if used >= t["emergencyWaterPercent"] or available <= t["emergencyMinFreeBytes"]:
        return "EMERGENCY"
    if used >= t["highWaterPercent"] or available <= t["minFreeBytes"]:
        return "HIGH"
    if previous_state in ("HIGH", "EMERGENCY"):
        if used > t["lowWaterPercent"] or available < t["targetFreeBytes"]:
            return "HIGH"
    return "NORMAL"


def _db_bytes(conn):
    return int(
        conn.execute("SELECT pg_database_size(current_database())").fetchone()[0]
    )


def _projection_backlog():
    uri = env_required("MONGODB_URI")
    database = env_required("MONGODB_DB_NAME")
    client = MongoClient(uri, serverSelectionTimeoutMS=3000)
    try:
        db = client[database]
        return int(db["telemetry_canonical_outbox"].count_documents({}))
    finally:
        client.close()


def _lifecycle_audit(storage_domain):
    base = os.getenv("TELEMETRY_STORE_URL", "").rstrip("/")
    token = os.getenv("TELEMETRY_STORE_TOKEN", "").strip()
    if not base or not token:
        raise GuardianBlocked("P8_AUDIT_ENDPOINT_UNAVAILABLE")
    payload = json.dumps({"storageDomain": storage_domain}).encode()
    request = Request(
        f"{base}/lifecycle/audit",
        data=payload,
        method="POST",
        headers={
            "authorization": f"Bearer {token}",
            "content-type": "application/json",
        },
    )
    try:
        with urlopen(request, timeout=8) as response:
            body = json.loads(response.read().decode())
            if response.status != 200:
                raise GuardianBlocked("P8_AUDIT_FAILED")
    except Exception as error:
        if isinstance(error, GuardianBlocked):
            raise
        raise GuardianBlocked(f"P8_AUDIT_UNAVAILABLE:{error}") from error
    if body.get("status") != "HEALTHY":
        raise GuardianBlocked("P8_LIFECYCLE_SAFETY_NOT_HEALTHY")
    return body


def _p8_ready(conn, dataset, start, end):
    row = conn.execute(
        """
        SELECT r.lifecycle_range_id, r.policy_fingerprint, r.refresh_strategy,
          s.status, s.policy_fingerprint
        FROM telemetry_lifecycle_ranges r
        LEFT JOIN telemetry_lifecycle_safety s
          ON s.storage_domain = %s
        WHERE r.dataset=%s
          AND r.range_start=%s
          AND r.range_end=%s
          AND r.state='RAW_RETIREMENT_READY'
        ORDER BY r.revision DESC
        LIMIT 1
        """,
        (
            os.getenv("GUARDIAN_STORAGE_DOMAIN", "timescale-primary").strip(),
            dataset,
            start,
            end,
        ),
    ).fetchone()
    if not row:
        return False, None, "P8_RANGE_NOT_RETIREMENT_READY"
    if row[2] != "IMMUTABLE_P3_TABLES_NO_CAGG_REFRESH":
        return False, str(row[0]), "P8_REFRESH_EXCLUSION_NOT_CERTIFIED"
    if row[3] != "HEALTHY" or row[4] != row[1]:
        return False, str(row[0]), "P8_POLICY_FINGERPRINT_NOT_HEALTHY"
    return True, str(row[0]), None


def _migration_ready(conn):
    run = conn.execute(
        """
        SELECT migration_run_id, mode, status
        FROM telemetry_migration_runs
        ORDER BY started_at DESC
        LIMIT 1
        """
    ).fetchone()
    if not run:
        return False, "P5_MIGRATION_MISSING"
    if run[1] != "RETENTION_ELIGIBLE" or run[2] not in ("RUNNING", "COMPLETED"):
        return False, "P5_NOT_RETENTION_ELIGIBLE"
    return True, str(run[0])


def _coverage(conn, table, start, end, state_column, required_state):
    rows = conn.execute(
        f"""
        SELECT range_start, range_end
        FROM {table}
        WHERE range_start < %s AND range_end > %s
          AND {state_column} = %s
        ORDER BY range_start
        """,
        (end, start, required_state),
    ).fetchall()
    cursor = start
    for left, right in rows:
        if right <= cursor:
            continue
        if left > cursor:
            return False
        cursor = max(cursor, right)
        if cursor >= end:
            return True
    return False


def _p5_range_frozen(conn, start, end):
    rows = conn.execute(
        """
        SELECT range_start, range_end
        FROM telemetry_migration_ranges
        WHERE dataset = 'telemetry_hourly'
          AND state = 'FROZEN'
          AND range_start < %s AND range_end > %s
        ORDER BY range_start
        """,
        (end, start),
    ).fetchall()
    cursor = start
    for left, right in rows:
        if right <= cursor:
            continue
        if left > cursor:
            return False
        cursor = max(cursor, right)
        if cursor >= end:
            return True
    return False


def _p3_frozen(conn, start, end):
    rows = conn.execute(
        """
        SELECT range_start, range_end
        FROM telemetry_history_coverage
        WHERE dataset = 'telemetry'
          AND resolution = 'HOURLY'
          AND lifecycle = 'FROZEN'
          AND range_start < %s AND range_end > %s
        ORDER BY range_start
        """,
        (end, start),
    ).fetchall()
    cursor = start
    for left, right in rows:
        if right <= cursor:
            continue
        if left > cursor:
            return False
        cursor = max(cursor, right)
        if cursor >= end:
            return True
    return False


def _holds(conn, dataset, start, end):
    return int(
        conn.execute(
            """
            SELECT count(*)
            FROM telemetry_retention_holds
            WHERE active = TRUE
              AND (dataset IS NULL OR dataset = %s)
              AND (
                range_start IS NULL
                OR range_end IS NULL
                OR (range_start < %s AND range_end > %s)
              )
            """,
            (dataset, end, start),
        ).fetchone()[0]
    )


def _open_reconciliation(conn):
    return int(
        conn.execute(
            """
            SELECT count(*)
            FROM telemetry_reconciliation_log
            WHERE status = 'OPEN'
            """
        ).fetchone()[0]
    )


def _archive_committed(conn, dataset, start, end):
    exists = conn.execute(
        "SELECT to_regclass('telemetry_archive_catalog')"
    ).fetchone()[0]
    if exists is None:
        return False, None
    row = conn.execute(
        """
        SELECT archive_id
        FROM telemetry_archive_catalog
        WHERE dataset = %s
          AND range_start <= %s
          AND range_end >= %s
          AND state = 'COMMITTED'
        ORDER BY committed_at DESC
        LIMIT 1
        """,
        (dataset, start, end),
    ).fetchone()
    return (row is not None, str(row[0]) if row else None)


def _policy(conn, dataset):
    row = conn.execute(
        """
        SELECT retention_class, archive_policy, enabled
        FROM telemetry_retention_policy
        WHERE dataset = %s
        """,
        (dataset,),
    ).fetchone()
    if not row:
        return {
            "retentionClass": "PROTECTED_NO_POLICY",
            "archivePolicy": "NONE",
            "enabled": False,
        }
    return {
        "retentionClass": row[0],
        "archivePolicy": row[1],
        "enabled": bool(row[2]),
    }


def discover_chunks(conn):
    rows = conn.execute(
        """
        SELECT hypertable_name, chunk_schema, chunk_name,
          range_start, range_end,
          pg_total_relation_size(
            (quote_ident(chunk_schema) || '.' || quote_ident(chunk_name))::regclass
          ) AS bytes
        FROM timescaledb_information.chunks
        WHERE hypertable_schema = 'public'
          AND hypertable_name = ANY(%s)
        ORDER BY range_start, hypertable_name, chunk_name
        """,
        (sorted(RAW_DATASETS),),
    ).fetchall()
    return [
        {
            "dataset": row[0],
            "chunkSchema": row[1],
            "chunkName": row[2],
            "rangeStart": row[3],
            "rangeEnd": row[4],
            "estimatedBytes": int(row[5] or 0),
        }
        for row in rows
    ]


def _chunk_exists(conn, chunk):
    return (
        conn.execute(
            """
            SELECT 1
            FROM timescaledb_information.chunks
            WHERE chunk_schema = %s AND chunk_name = %s
            """,
            (chunk["chunkSchema"], chunk["chunkName"]),
        ).fetchone()
        is not None
    )


def _p1_fingerprint(conn, dataset, start, end, identities=None):
    if dataset != "telemetry_samples":
        return None, []
    identities = identities or [
        row[0]
        for row in conn.execute(
            """
            SELECT DISTINCT breaker_id
            FROM telemetry_samples
            WHERE observed_at >= %s AND observed_at < %s
              AND breaker_id IS NOT NULL
            ORDER BY breaker_id
            """,
            (start, end),
        ).fetchall()
    ]
    if not identities:
        return None, []
    rows = conn.execute(
        """
        SELECT energy_identity_id, baseline_status, epoch_id, authority_version,
          source_identity, last_integration_at, last_power_w,
          energy_lifetime_kwh, pending_energy_kwh,
          covered_seconds, integrated_intervals, gap_intervals,
          quality, calibration_version
        FROM telemetry_energy_state
        WHERE energy_identity_id = ANY(%s)
        ORDER BY energy_identity_id
        """,
        (identities,),
    ).fetchall()
    payload = json.dumps(
        [[str(value) if isinstance(value, datetime) else value for value in row] for row in rows],
        sort_keys=True,
        default=str,
        separators=(",", ":"),
    )
    return hashlib.sha256(payload.encode()).hexdigest(), identities


def _p2_fingerprint(conn):
    rows = conn.execute(
        """
        SELECT target_id, target_type, source_identity, binding_id,
          received_at, md5(sample::text)
        FROM telemetry_current_state
        ORDER BY target_id, target_type, source_identity, binding_id
        """
    ).fetchall()
    payload = json.dumps(
        [[str(value) if isinstance(value, datetime) else value for value in row] for row in rows],
        separators=(",", ":"),
    )
    return hashlib.sha256(payload.encode()).hexdigest()


def _history_probe(identity, start, end):
    base = os.getenv("TELEMETRY_STORE_URL", "").rstrip("/")
    token = os.getenv("TELEMETRY_STORE_TOKEN", "").strip()
    if not base or not token or not identity:
        raise GuardianBlocked("P4_PROBE_UNAVAILABLE")
    params = urlencode(
        {
            "energyIdentityId": identity,
            "from": start.isoformat(),
            "to": end.isoformat(),
            "resolution": "HOURLY",
            "pointBudget": "5000",
        }
    )
    request = Request(
        f"{base}/canonical-history?{params}",
        headers={"authorization": f"Bearer {token}"},
    )
    with urlopen(request, timeout=5) as response:
        if response.status != 200:
            raise GuardianBlocked("P4_PROBE_FAILED")
        body = json.loads(response.read().decode())
    semantic = {
        "effectiveResolution": body.get("effectiveResolution"),
        "coverage": body.get("coverage"),
        "gapCount": body.get("gapCount"),
        "points": body.get("points"),
    }
    digest = hashlib.sha256(
        json.dumps(semantic, sort_keys=True, separators=(",", ":")).encode()
    ).hexdigest()
    return digest


def _eligible(
    conn,
    chunk,
    pressure_state,
    profile,
    authorization,
    backlog,
    now,
):
    dataset = chunk["dataset"]
    start = chunk["rangeStart"]
    end = chunk["rangeEnd"]
    reasons = []
    evidence = {}

    policy = _policy(conn, dataset)
    evidence["policy"] = policy
    if not policy["enabled"]:
        reasons.append("POLICY_DISABLED")
    if policy["retentionClass"] not in ("RAW_RETIRABLE", "RAW_ARCHIVE_REQUIRED"):
        reasons.append("DATASET_NOT_RETIRABLE")
    if authorization and dataset not in authorization["datasetAllowlist"]:
        reasons.append("DATASET_NOT_AUTHORIZED")

    if not _p5_range_frozen(conn, start, end):
        reasons.append("P5_RANGE_NOT_FROZEN")
    if not _p3_frozen(conn, start, end):
        reasons.append("P3_HOURLY_NOT_FROZEN")

    p8_ok, lifecycle_id, p8_reason = _p8_ready(conn, dataset, start, end)
    if not p8_ok:
        reasons.append(p8_reason)
    evidence["lifecycleRangeId"] = lifecycle_id

    if backlog != 0:
        reasons.append("CANONICAL_PROJECTION_BACKLOG")

    if _open_reconciliation(conn):
        reasons.append("OPEN_RECONCILIATION")

    if _holds(conn, dataset, start, end):
        reasons.append("RETENTION_HOLD")

    min_window = timedelta(seconds=profile["minimumRawWindowSeconds"])
    inside_window = end > now - min_window
    emergency_breach = False
    if inside_window:
        if (
            pressure_state == "EMERGENCY"
            and profile["thresholds"]["allowEmergencyRawWindowBreach"]
        ):
            emergency_breach = True
        else:
            reasons.append("MIN_RAW_WINDOW")

    archive_id = None
    if policy["archivePolicy"] == "REQUIRED" or policy["retentionClass"] == "RAW_ARCHIVE_REQUIRED":
        committed, archive_id = _archive_committed(conn, dataset, start, end)
        if not committed:
            reasons.append("ARCHIVE_REQUIRED_NOT_COMMITTED")
    evidence["archiveId"] = archive_id
    evidence["emergencyWindowBreach"] = emergency_breach
    evidence["projectionBacklog"] = backlog

    return len(reasons) == 0, reasons, evidence


def _insert_cycle(conn, storage_domain, mode, pressure, snapshot, db_bytes):
    cycle_id = uuid.uuid4()
    conn.execute(
        """
        INSERT INTO telemetry_guardian_cycles (
          cycle_id, storage_domain, guardian_version, mode, pressure_state,
          filesystem_before, database_bytes
        ) VALUES (%s,%s,%s,%s,%s,%s,%s)
        """,
        (
            cycle_id,
            storage_domain,
            GUARDIAN_VERSION,
            mode,
            pressure,
            Jsonb(snapshot),
            db_bytes,
        ),
    )
    return cycle_id


def _finish_cycle(
    conn,
    cycle_id,
    pressure,
    after,
    eligible_bytes,
    blocked_bytes,
    oldest_eligible,
    action_count,
    reclaimed,
    blocked_reason=None,
    error=None,
):
    conn.execute(
        """
        UPDATE telemetry_guardian_cycles
        SET pressure_state=%s, filesystem_after=%s,
          eligible_bytes=%s, blocked_bytes=%s, oldest_eligible_at=%s,
          action_count=%s, reclaimed_bytes=%s,
          blocked_reason=%s, error=%s,
          completed_at=NOW(), heartbeat_at=NOW()
        WHERE cycle_id=%s
        """,
        (
            pressure,
            Jsonb(after),
            eligible_bytes,
            blocked_bytes,
            oldest_eligible,
            action_count,
            reclaimed,
            blocked_reason,
            error,
            cycle_id,
        ),
    )


def _update_runtime(conn, storage_domain, requested_mode, effective_mode, pressure, error=None):
    conn.execute(
        """
        INSERT INTO telemetry_guardian_runtime_state (
          storage_domain, requested_mode, effective_mode,
          pressure_state, last_successful_cycle_at, last_error, updated_at
        ) VALUES (%s,%s,%s,%s,NOW(),%s,NOW())
        ON CONFLICT (storage_domain)
        DO UPDATE SET
          requested_mode=EXCLUDED.requested_mode,
          effective_mode=EXCLUDED.effective_mode,
          pressure_state=EXCLUDED.pressure_state,
          last_successful_cycle_at=CASE
            WHEN EXCLUDED.last_error IS NULL THEN NOW()
            ELSE telemetry_guardian_runtime_state.last_successful_cycle_at
          END,
          last_error=EXCLUDED.last_error,
          updated_at=NOW()
        """,
        (storage_domain, requested_mode, effective_mode, pressure, error),
    )


def _mark_raw_dropped(conn, chunk, evidence, actor="storage-guardian"):
    lifecycle_id = evidence.get("lifecycleRangeId")
    if not lifecycle_id:
        raise GuardianBlocked("P8_LIFECYCLE_RANGE_MISSING")
    row = conn.execute(
        """
        SELECT state, rollup_revision, raw_watermark,
          verification_ref, policy_fingerprint, archive_id
        FROM telemetry_lifecycle_ranges
        WHERE lifecycle_range_id=%s
          AND dataset=%s
          AND range_start=%s
          AND range_end=%s
        FOR UPDATE
        """,
        (
            lifecycle_id,
            chunk["dataset"],
            chunk["rangeStart"],
            chunk["rangeEnd"],
        ),
    ).fetchone()
    if not row or row[0] != "RAW_RETIREMENT_READY":
        raise GuardianBlocked("P8_LIFECYCLE_NOT_READY_AT_DROP_COMMIT")
    if _chunk_exists(conn, chunk):
        raise GuardianBlocked("P8_CANNOT_MARK_DROPPED_WHILE_CHUNK_EXISTS")

    conn.execute(
        """
        UPDATE telemetry_lifecycle_ranges
        SET state='RAW_DROPPED', raw_dropped_at=NOW(), updated_at=NOW()
        WHERE lifecycle_range_id=%s
        """,
        (lifecycle_id,),
    )
    conn.execute(
        """
        INSERT INTO telemetry_lifecycle_events (
          lifecycle_event_id, lifecycle_range_id, dataset,
          range_start, range_end, previous_state, new_state,
          rollup_revision, raw_watermark, verification_ref,
          policy_fingerprint, archive_id, actor, reason
        ) VALUES (
          %s,%s,%s,%s,%s,'RAW_RETIREMENT_READY','RAW_DROPPED',
          %s,%s,%s,%s,%s,%s,%s
        )
        """,
        (
            uuid.uuid4(),
            lifecycle_id,
            chunk["dataset"],
            chunk["rangeStart"],
            chunk["rangeEnd"],
            row[1],
            Jsonb(row[2] or {}),
            Jsonb(row[3] or {}),
            row[4],
            row[5],
            actor,
            "P6 verified physical chunk retirement",
        ),
    )

    bounds = conn.execute(
        """
        SELECT min(range_start), max(range_end)
        FROM timescaledb_information.chunks
        WHERE hypertable_schema='public' AND hypertable_name=%s
        """,
        (chunk["dataset"],),
    ).fetchone()
    conn.execute(
        """
        INSERT INTO telemetry_dataset_watermark (
          dataset, resolution, available_from, available_to,
          metadata, updated_at
        ) VALUES (%s,'RAW',%s,%s,%s,NOW())
        ON CONFLICT (dataset, resolution)
        DO UPDATE SET
          available_from=EXCLUDED.available_from,
          available_to=EXCLUDED.available_to,
          metadata=telemetry_dataset_watermark.metadata || EXCLUDED.metadata,
          updated_at=NOW()
        """,
        (
            chunk["dataset"],
            bounds[0],
            bounds[1],
            Jsonb(
                {
                    "lastRetiredChunk": (
                        f"{chunk['chunkSchema']}.{chunk['chunkName']}"
                    ),
                    "lastRetiredAt": utcnow().isoformat(),
                }
            ),
        ),
    )


def _drop_exact_chunk(conn, chunk):
    rows = conn.execute(
        """
        SELECT drop_chunks(
          %s::regclass,
          older_than => %s::timestamptz,
          newer_than => %s::timestamptz
        )
        """,
        (
            f"public.{chunk['dataset']}",
            chunk["rangeEnd"],
            chunk["rangeStart"],
        ),
    ).fetchall()
    return [str(row[0]) for row in rows]


def _reconcile_unfinished_intents(conn):
    rows = conn.execute(
        """
        SELECT action_id, dataset, chunk_schema, chunk_name
        FROM telemetry_retirement_actions
        WHERE state = 'INTENT'
        ORDER BY started_at
        """
    ).fetchall()
    for action_id, dataset, schema, name in rows:
        exists = conn.execute(
            """
            SELECT 1 FROM timescaledb_information.chunks
            WHERE chunk_schema=%s AND chunk_name=%s
            """,
            (schema, name),
        ).fetchone()
        conn.execute(
            """
            UPDATE telemetry_retirement_actions
            SET state=%s, completed_at=NOW(),
              error=CASE WHEN %s THEN 'INTENT_RECOVERED_CHUNK_STILL_PRESENT'
                         ELSE NULL END
            WHERE action_id=%s
            """,
            ("FAILED" if exists else "RECONCILED", bool(exists), action_id),
        )


def cycle():
    dsn = env_required("TIMESCALE_DSN")
    storage_path = env_required("GUARDIAN_STORAGE_PATH")
    storage_domain = os.getenv("GUARDIAN_STORAGE_DOMAIN", "timescale-primary").strip()
    requested_mode = os.getenv("GUARDIAN_MODE", "OBSERVE").strip().upper()
    if requested_mode not in ("OBSERVE", "DRY_RUN", "ACTIVE"):
        raise RuntimeError("GUARDIAN_MODE must be OBSERVE, DRY_RUN or ACTIVE")

    before = filesystem_snapshot(storage_path)
    # Autocommit keeps read-only probes outside an implicit outer transaction.
    # Destructive/audit phases below use explicit conn.transaction() blocks so
    # INTENT, DROP and RESULT are real commits rather than nested savepoints.
    with psycopg.connect(dsn, autocommit=True) as conn:
        locked = bool(
            conn.execute("SELECT pg_try_advisory_lock(%s)", (LOCK_KEY,)).fetchone()[0]
        )
        if not locked:
            return {"status": "FOLLOWER", "mode": requested_mode}

        try:
            with conn.transaction():
                _reconcile_unfinished_intents(conn)
            manual = conn.execute(
                """
                SELECT manual_pause, paused_reason
                FROM telemetry_guardian_runtime_state
                WHERE storage_domain=%s
                """,
                (storage_domain,),
            ).fetchone()
            if manual and manual[0]:
                snapshot = filesystem_snapshot(storage_path)
                with conn.transaction():
                    cycle_id = _insert_cycle(
                        conn,
                        storage_domain,
                        requested_mode,
                        "PAUSED",
                        snapshot,
                        _db_bytes(conn),
                    )
                    _finish_cycle(
                        conn,
                        cycle_id,
                        "PAUSED",
                        snapshot,
                        0,
                        0,
                        None,
                        0,
                        0,
                        manual[1] or "MANUAL_PAUSE",
                    )
                return {
                    "cycleId": str(cycle_id),
                    "mode": "OBSERVE",
                    "pressure": "PAUSED",
                    "blockedReason": manual[1] or "MANUAL_PAUSE",
                }

            try:
                observe_if_due(dsn, storage_path, storage_domain)
            except CapacityError as error:
                raise GuardianBlocked(f"CAPACITY_DRIFT_OBSERVATION_FAILED:{error}") from error
            profile = load_profile(conn, storage_domain)
            previous = conn.execute(
                """
                SELECT pressure_state
                FROM telemetry_guardian_runtime_state
                WHERE storage_domain=%s
                """,
                (storage_domain,),
            ).fetchone()
            pressure = _pressure(before, profile, previous[0] if previous else None)
            db_bytes = _db_bytes(conn)
            cycle_id = _insert_cycle(
                conn, storage_domain, requested_mode, pressure, before, db_bytes
            )

            if profile is None:
                with conn.transaction():
                    _finish_cycle(
                        conn, cycle_id, "UNCONFIGURED", before, 0, 0, None, 0, 0,
                        "CAPACITY_PROFILE_NOT_APPROVED",
                    )
                    _update_runtime(
                        conn, storage_domain, requested_mode, "OBSERVE", "UNCONFIGURED"
                    )
                return {"cycleId": str(cycle_id), "pressure": "UNCONFIGURED"}

            if before["totalBytes"] != profile["filesystemCapacityBytes"]:
                raise GuardianBlocked("CAPACITY_PROFILE_FILESYSTEM_CHANGED")

            _lifecycle_audit(storage_domain)

            authorization = load_authorization(
                conn, storage_domain, profile["capacityProfileId"]
            )
            effective_mode = requested_mode
            if requested_mode == "ACTIVE" and authorization is None:
                effective_mode = "OBSERVE"
                pressure = "PAUSED"

            migration_ok, migration_ref = _migration_ready(conn)
            backlog = _projection_backlog()
            chunks = discover_chunks(conn)
            candidates = []
            blocked = []
            now = utcnow()

            blocked_frontier = set()
            # v1 intentionally keeps one contiguous RAW retirement frontier.
            # P8 protects rollups by exact range, but P4 RAW availability uses a
            # monotonic watermark and therefore does not represent internal holes.
            exact_range_exclusion = False
            for chunk in chunks:
                ok, reasons, evidence = _eligible(
                    conn,
                    chunk,
                    pressure,
                    profile,
                    authorization,
                    backlog,
                    now,
                )
                evidence["migrationRef"] = migration_ref
                if not migration_ok:
                    ok = False
                    reasons = list(reasons) + ["P5_MIGRATION_NOT_READY"]
                if chunk["dataset"] in blocked_frontier and not exact_range_exclusion:
                    ok = False
                    reasons = list(reasons) + ["RETIREMENT_HOLE_NOT_CERTIFIED"]
                if not ok:
                    blocked_frontier.add(chunk["dataset"])
                item = {**chunk, "eligible": ok, "reasons": reasons, "evidence": evidence}
                (candidates if ok else blocked).append(item)

            eligible_bytes = sum(item["estimatedBytes"] for item in candidates)
            blocked_bytes = sum(item["estimatedBytes"] for item in blocked)
            oldest = candidates[0]["rangeStart"] if candidates else None

            if pressure == "NORMAL" or effective_mode == "OBSERVE":
                with conn.transaction():
                    _finish_cycle(
                        conn,
                        cycle_id,
                        pressure,
                        before,
                        eligible_bytes,
                        blocked_bytes,
                        oldest,
                        0,
                        0,
                    )
                    _update_runtime(
                        conn, storage_domain, requested_mode, effective_mode, pressure
                    )
                return {
                    "cycleId": str(cycle_id),
                    "mode": effective_mode,
                    "pressure": pressure,
                    "eligibleChunks": len(candidates),
                    "blockedChunks": len(blocked),
                }

            if not candidates:
                blocked_state = "BLOCKED"
                with conn.transaction():
                    _finish_cycle(
                        conn,
                        cycle_id,
                        blocked_state,
                        before,
                        0,
                        blocked_bytes,
                        None,
                        0,
                        0,
                        "NO_ELIGIBLE_RAW",
                    )
                    _update_runtime(
                        conn, storage_domain, requested_mode, effective_mode, blocked_state
                    )
                return {
                    "cycleId": str(cycle_id),
                    "mode": effective_mode,
                    "pressure": blocked_state,
                    "blockedReason": "NO_ELIGIBLE_RAW",
                }

            if effective_mode == "DRY_RUN":
                with conn.transaction():
                    for candidate in candidates[
                        : profile["thresholds"]["maxChunksPerCycle"]
                    ]:
                        conn.execute(
                            """
                            INSERT INTO telemetry_retirement_actions (
                              action_id, cycle_id, dataset, chunk_schema, chunk_name,
                              range_start, range_end, state, reason,
                              emergency_window_breach, estimated_reclaim_bytes,
                              eligibility_evidence, filesystem_before, completed_at
                            ) VALUES (
                              %s,%s,%s,%s,%s,%s,%s,'DRY_RUN',%s,%s,%s,%s,%s,NOW()
                            )
                            """,
                            (
                                uuid.uuid4(),
                                cycle_id,
                                candidate["dataset"],
                                candidate["chunkSchema"],
                                candidate["chunkName"],
                                candidate["rangeStart"],
                                candidate["rangeEnd"],
                                pressure,
                                bool(candidate["evidence"]["emergencyWindowBreach"]),
                                candidate["estimatedBytes"],
                                Jsonb(candidate["evidence"]),
                                Jsonb(before),
                            ),
                        )
                    _finish_cycle(
                        conn,
                        cycle_id,
                        pressure,
                        before,
                        eligible_bytes,
                        blocked_bytes,
                        oldest,
                        min(len(candidates), profile["thresholds"]["maxChunksPerCycle"]),
                        0,
                    )
                    _update_runtime(
                        conn, storage_domain, requested_mode, effective_mode, pressure
                    )
                return {
                    "cycleId": str(cycle_id),
                    "mode": "DRY_RUN",
                    "pressure": pressure,
                    "plan": candidates[
                        : profile["thresholds"]["maxChunksPerCycle"]
                    ],
                }

            if effective_mode != "ACTIVE":
                raise GuardianBlocked("GUARDIAN_ACTIVE_NOT_AUTHORIZED")

            actions = 0
            reclaimed = 0
            after = before
            for candidate in candidates:
                if actions >= profile["thresholds"]["maxChunksPerCycle"]:
                    break
                if (
                    reclaimed + candidate["estimatedBytes"]
                    > profile["thresholds"]["maxReclaimBytesPerCycle"]
                    and actions > 0
                ):
                    break

                # Revalidate all gates immediately before the destructive operation.
                current_backlog = _projection_backlog()
                ok, reasons, evidence = _eligible(
                    conn,
                    candidate,
                    pressure,
                    profile,
                    authorization,
                    current_backlog,
                    utcnow(),
                )
                if not ok:
                    break

                p1_before, identities = _p1_fingerprint(
                    conn,
                    candidate["dataset"],
                    candidate["rangeStart"],
                    candidate["rangeEnd"],
                )
                p2_before = _p2_fingerprint(conn)
                history_before = None
                if candidate["dataset"] == "telemetry_samples" and identities:
                    history_before = _history_probe(
                        identities[0],
                        candidate["rangeStart"],
                        candidate["rangeEnd"],
                    )

                action_id = uuid.uuid4()
                with conn.transaction():
                    conn.execute(
                        """
                        INSERT INTO telemetry_retirement_actions (
                          action_id, cycle_id, dataset, chunk_schema, chunk_name,
                          range_start, range_end, state, reason,
                          emergency_window_breach, estimated_reclaim_bytes,
                          eligibility_evidence, archive_id, filesystem_before
                        ) VALUES (
                          %s,%s,%s,%s,%s,%s,%s,'INTENT',%s,%s,%s,%s,%s,%s
                        )
                        """,
                        (
                            action_id,
                            cycle_id,
                            candidate["dataset"],
                            candidate["chunkSchema"],
                            candidate["chunkName"],
                            candidate["rangeStart"],
                            candidate["rangeEnd"],
                            pressure,
                            bool(evidence["emergencyWindowBreach"]),
                            candidate["estimatedBytes"],
                            Jsonb(
                                {
                                    **evidence,
                                    "p1FingerprintBefore": p1_before,
                                    "p2FingerprintBefore": p2_before,
                                    "p4SemanticHashBefore": history_before,
                                }
                            ),
                            evidence.get("archiveId"),
                            Jsonb(after),
                        ),
                    )

                try:
                    with conn.transaction():
                        _drop_exact_chunk(conn, candidate)
                    if _chunk_exists(conn, candidate):
                        raise GuardianBlocked("CHUNK_STILL_PRESENT_AFTER_DROP")

                    p1_after, _ = _p1_fingerprint(
                        conn,
                        candidate["dataset"],
                        candidate["rangeStart"],
                        candidate["rangeEnd"],
                        identities,
                    )
                    p2_after = _p2_fingerprint(conn)
                    if p1_before != p1_after:
                        raise GuardianBlocked("P1_CHANGED_AFTER_RAW_DROP")
                    if p2_before != p2_after:
                        raise GuardianBlocked("P2_CHANGED_AFTER_RAW_DROP")
                    if history_before is not None and identities:
                        history_after = _history_probe(
                            identities[0],
                            candidate["rangeStart"],
                            candidate["rangeEnd"],
                        )
                        if history_before != history_after:
                            raise GuardianBlocked("P4_CHANGED_AFTER_RAW_DROP")

                    next_snapshot = filesystem_snapshot(storage_path)
                    # Filesystem allocators may report asynchronously; audit both
                    # physical measurement and chunk-estimated bytes.
                    actual = max(
                        0,
                        int(next_snapshot["availableBytes"]) - int(after["availableBytes"]),
                    )
                    with conn.transaction():
                        _mark_raw_dropped(conn, candidate, evidence)
                        if evidence.get("emergencyWindowBreach") is True:
                            conn.execute(
                                """
                                UPDATE telemetry_guardian_runtime_state
                                SET emergency_window_breach_count =
                                      emergency_window_breach_count + 1,
                                    updated_at=NOW()
                                WHERE storage_domain=%s
                                """,
                                (storage_domain,),
                            )
                        conn.execute(
                            """
                            UPDATE telemetry_retirement_actions
                            SET state='SUCCESS', actual_reclaimed_bytes=%s,
                              filesystem_after=%s, completed_at=NOW()
                            WHERE action_id=%s
                            """,
                            (actual, Jsonb(next_snapshot), action_id),
                        )
                    after = next_snapshot
                    reclaimed += max(actual, candidate["estimatedBytes"])
                    actions += 1

                    pressure = _pressure(after, profile, pressure)
                    t = profile["thresholds"]
                    if (
                        after["usedPercent"] <= t["lowWaterPercent"]
                        and after["availableBytes"] >= t["targetFreeBytes"]
                    ):
                        break
                except Exception as error:
                    with conn.transaction():
                        conn.execute(
                            """
                            UPDATE telemetry_retirement_actions
                            SET state='FAILED', error=%s,
                              filesystem_after=%s, completed_at=NOW()
                            WHERE action_id=%s
                            """,
                            (str(error), Jsonb(filesystem_snapshot(storage_path)), action_id),
                        )
                        _update_runtime(
                            conn,
                            storage_domain,
                            requested_mode,
                            "OBSERVE",
                            "PAUSED",
                            str(error),
                        )
                    raise

            with conn.transaction():
                final_pressure = _pressure(after, profile, pressure)
                _finish_cycle(
                    conn,
                    cycle_id,
                    final_pressure,
                    after,
                    eligible_bytes,
                    blocked_bytes,
                    oldest,
                    actions,
                    reclaimed,
                )
                _update_runtime(
                    conn, storage_domain, requested_mode, "ACTIVE", final_pressure
                )
            return {
                "cycleId": str(cycle_id),
                "mode": "ACTIVE",
                "pressure": final_pressure,
                "actions": actions,
                "reclaimedBytes": reclaimed,
            }
        finally:
            try:
                conn.execute("SELECT pg_advisory_unlock(%s)", (LOCK_KEY,))
            except Exception:
                pass


def main():
    storage_domain = os.getenv("GUARDIAN_STORAGE_DOMAIN", "timescale-primary").strip()
    while True:
        try:
            result = cycle()
            print(json.dumps(result, default=str, separators=(",", ":")), flush=True)
        except Exception as error:
            print(
                json.dumps(
                    {
                        "storageDomain": storage_domain,
                        "status": "ERROR",
                        "error": str(error),
                        "at": utcnow().isoformat(),
                    },
                    separators=(",", ":"),
                ),
                flush=True,
            )
        interval = max(5, int(os.getenv("GUARDIAN_OBSERVE_INTERVAL_SECONDS", "60")))
        time.sleep(interval)


if __name__ == "__main__":
    main()
