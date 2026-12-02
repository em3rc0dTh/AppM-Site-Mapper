import argparse
import json
import math
import os
import statistics
import uuid
from datetime import datetime, timezone

import psycopg
from psycopg.types.json import Jsonb
from pymongo import MongoClient


UTC = timezone.utc
SECONDS_PER_DAY = 86400.0
DAYS_PER_YEAR = 365.0
RAW_DATASETS = ("telemetry_samples",)
PERMANENT_DATASETS = (
    "telemetry_rollup_hourly",
    "telemetry_rollup_daily",
    "telemetry_rollup_monthly",
    "telemetry_energy_state",
    "telemetry_current_state",
    "telemetry_migration_runs",
    "telemetry_migration_ranges",
    "telemetry_reconciliation_log",
    "telemetry_archive_catalog",
    "telemetry_archive_objects",
    "telemetry_lifecycle_ranges",
    "telemetry_lifecycle_events",
    "telemetry_guardian_cycles",
    "telemetry_retirement_actions",
)
PROTECTED_DATASETS = (
    "telemetry_entity_samples",
    "industrial_observations",
)


class CapacityError(Exception):
    pass


def utcnow():
    return datetime.now(UTC)


def canonical_json(value):
    return json.dumps(
        value,
        sort_keys=True,
        separators=(",", ":"),
        default=str,
    )


def statvfs_snapshot(path):
    stat = os.statvfs(path)
    total = int(stat.f_blocks * stat.f_frsize)
    free = int(stat.f_bfree * stat.f_frsize)
    available = int(stat.f_bavail * stat.f_frsize)
    return {
        "path": path,
        "totalBytes": total,
        "freeBytes": free,
        "availableBytes": available,
        "usedBytes": max(0, total - free),
    }


def _is_hypertable(conn, table):
    return (
        conn.execute(
            """
            SELECT 1
            FROM timescaledb_information.hypertables
            WHERE hypertable_schema='public' AND hypertable_name=%s
            """,
            (table,),
        ).fetchone()
        is not None
    )


def _table_sizes(conn, table):
    exists = conn.execute("SELECT to_regclass(%s)", (f"public.{table}",)).fetchone()[0]
    if exists is None:
        return {
            "exists": False,
            "heapBytes": 0,
            "indexBytes": 0,
            "toastAndOtherBytes": 0,
            "totalBytes": 0,
            "insertedTuples": 0,
            "liveTupleEstimate": 0,
        }

    if _is_hypertable(conn, table):
        row = conn.execute(
            """
            WITH chunks AS (
              SELECT chunk_schema, chunk_name
              FROM timescaledb_information.chunks
              WHERE hypertable_schema='public' AND hypertable_name=%s
            )
            SELECT
              COALESCE(SUM(pg_relation_size(
                (quote_ident(chunk_schema) || '.' || quote_ident(chunk_name))::regclass
              )), 0),
              COALESCE(SUM(pg_indexes_size(
                (quote_ident(chunk_schema) || '.' || quote_ident(chunk_name))::regclass
              )), 0),
              COALESCE(SUM(pg_total_relation_size(
                (quote_ident(chunk_schema) || '.' || quote_ident(chunk_name))::regclass
              )), 0)
            FROM chunks
            """,
            (table,),
        ).fetchone()
        stats = conn.execute(
            """
            SELECT
              COALESCE(SUM(s.n_tup_ins), 0),
              COALESCE(SUM(s.n_live_tup), 0)
            FROM timescaledb_information.chunks c
            LEFT JOIN pg_stat_all_tables s
              ON s.schemaname=c.chunk_schema AND s.relname=c.chunk_name
            WHERE c.hypertable_schema='public' AND c.hypertable_name=%s
            """,
            (table,),
        ).fetchone()
    else:
        row = conn.execute(
            """
            SELECT
              pg_relation_size(to_regclass(%s)),
              pg_indexes_size(to_regclass(%s)),
              pg_total_relation_size(to_regclass(%s))
            """,
            (f"public.{table}", f"public.{table}", f"public.{table}"),
        ).fetchone()
        stats = conn.execute(
            """
            SELECT COALESCE(n_tup_ins,0), COALESCE(n_live_tup,0)
            FROM pg_stat_user_tables
            WHERE schemaname='public' AND relname=%s
            """,
            (table,),
        ).fetchone() or (0, 0)

    heap = int(row[0] or 0)
    indexes = int(row[1] or 0)
    total = int(row[2] or 0)
    return {
        "exists": True,
        "heapBytes": heap,
        "indexBytes": indexes,
        "toastAndOtherBytes": max(0, total - heap - indexes),
        "totalBytes": total,
        "insertedTuples": int(stats[0] or 0),
        "liveTupleEstimate": int(stats[1] or 0),
    }


def _chunk_distribution(conn):
    rows = [
        int(row[0])
        for row in conn.execute(
            """
            SELECT pg_total_relation_size(
              (quote_ident(chunk_schema) || '.' || quote_ident(chunk_name))::regclass
            )
            FROM timescaledb_information.chunks
            WHERE hypertable_schema='public'
              AND hypertable_name = ANY(%s)
            ORDER BY 1
            """,
            (list(RAW_DATASETS),),
        ).fetchall()
        if row[0] is not None
    ]
    if not rows:
        return {
            "count": 0,
            "minBytes": 0,
            "medianBytes": 0,
            "p95Bytes": 0,
            "maxBytes": 0,
        }
    ordered = sorted(rows)
    p95_index = min(len(ordered) - 1, math.ceil(len(ordered) * 0.95) - 1)
    return {
        "count": len(ordered),
        "minBytes": ordered[0],
        "medianBytes": int(statistics.median(ordered)),
        "p95Bytes": ordered[p95_index],
        "maxBytes": ordered[-1],
    }


def _mongo_snapshot():
    uri = os.environ["MONGODB_URI"]
    database = os.environ["MONGODB_DB_NAME"]
    client = MongoClient(uri, serverSelectionTimeoutMS=5000)
    try:
        stats = client[database].command("dbStats", scale=1)
        collections = {}
        for name in (
            "industrial_events",
            "industrial_signal_history",
            "telemetry_canonical_outbox",
        ):
            collection = client[database][name]
            try:
                coll_stats = client[database].command("collStats", name, scale=1)
                collections[name] = {
                    "count": int(coll_stats.get("count", 0)),
                    "sizeBytes": int(coll_stats.get("size", 0)),
                    "storageBytes": int(coll_stats.get("storageSize", 0)),
                    "indexBytes": int(coll_stats.get("totalIndexSize", 0)),
                }
            except Exception:
                collections[name] = {
                    "count": int(collection.estimated_document_count()),
                    "sizeBytes": 0,
                    "storageBytes": 0,
                    "indexBytes": 0,
                }
        return {
            "dataBytes": int(stats.get("dataSize", 0)),
            "storageBytes": int(stats.get("storageSize", 0)),
            "indexBytes": int(stats.get("indexSize", 0)),
            "totalBytes": int(stats.get("storageSize", 0))
            + int(stats.get("indexSize", 0)),
            "collections": collections,
        }
    finally:
        client.close()


def capture_snapshot(dsn, storage_path):
    with psycopg.connect(dsn) as conn:
        tables = {}
        for table in sorted(set(RAW_DATASETS + PERMANENT_DATASETS + PROTECTED_DATASETS)):
            tables[table] = _table_sizes(conn, table)

        pg = conn.execute(
            """
            SELECT pg_current_wal_lsn()::text,
              temp_bytes,
              blk_read_time,
              blk_write_time,
              stats_reset
            FROM pg_stat_database
            WHERE datname=current_database()
            """
        ).fetchone()
        db_bytes = int(
            conn.execute("SELECT pg_database_size(current_database())").fetchone()[0]
        )
        timescale = conn.execute(
            "SELECT extversion FROM pg_extension WHERE extname='timescaledb'"
        ).fetchone()[0]

        return {
            "capturedAt": utcnow().isoformat(),
            "filesystem": statvfs_snapshot(storage_path),
            "postgres": {
                "databaseBytes": db_bytes,
                "walLsn": pg[0],
                "tempBytesCumulative": int(pg[1] or 0),
                "blockReadMsCumulative": float(pg[2] or 0.0),
                "blockWriteMsCumulative": float(pg[3] or 0.0),
                "statsReset": pg[4].isoformat() if pg[4] else None,
                "timescaleVersion": timescale,
                "tables": tables,
                "rawChunkDistribution": _chunk_distribution(conn),
            },
            "mongo": _mongo_snapshot(),
        }


def _wal_diff(conn, start_lsn, end_lsn):
    return int(
        conn.execute(
            "SELECT pg_wal_lsn_diff(%s::pg_lsn, %s::pg_lsn)",
            (end_lsn, start_lsn),
        ).fetchone()[0]
    )


def _positive_delta(end, start):
    return max(0, int(end or 0) - int(start or 0))


def derive_measurement(conn, start_snapshot, end_snapshot):
    started = datetime.fromisoformat(start_snapshot["capturedAt"])
    ended = datetime.fromisoformat(end_snapshot["capturedAt"])
    duration = (ended - started).total_seconds()
    if duration <= 0:
        raise CapacityError("measurement duration must be positive")
    if (
        start_snapshot["postgres"].get("statsReset")
        != end_snapshot["postgres"].get("statsReset")
    ):
        raise CapacityError(
            "PostgreSQL statistics reset during measurement window; rerun measurement"
        )

    tables = {}
    all_tables = set(start_snapshot["postgres"]["tables"]) | set(
        end_snapshot["postgres"]["tables"]
    )
    for name in sorted(all_tables):
        before = start_snapshot["postgres"]["tables"].get(name, {})
        after = end_snapshot["postgres"]["tables"].get(name, {})
        tables[name] = {
            "rowsInserted": _positive_delta(
                after.get("insertedTuples"), before.get("insertedTuples")
            ),
            "totalBytesDelta": _positive_delta(
                after.get("totalBytes"), before.get("totalBytes")
            ),
            "heapBytesDelta": _positive_delta(
                after.get("heapBytes"), before.get("heapBytes")
            ),
            "indexBytesDelta": _positive_delta(
                after.get("indexBytes"), before.get("indexBytes")
            ),
            "toastAndOtherBytesDelta": _positive_delta(
                after.get("toastAndOtherBytes"), before.get("toastAndOtherBytes")
            ),
        }

    wal_bytes = _wal_diff(
        conn,
        start_snapshot["postgres"]["walLsn"],
        end_snapshot["postgres"]["walLsn"],
    )
    fs_growth = _positive_delta(
        end_snapshot["filesystem"]["usedBytes"],
        start_snapshot["filesystem"]["usedBytes"],
    )
    mongo_growth = _positive_delta(
        end_snapshot["mongo"]["totalBytes"],
        start_snapshot["mongo"]["totalBytes"],
    )
    raw_growth = sum(
        tables.get(name, {}).get("totalBytesDelta", 0) for name in RAW_DATASETS
    )
    permanent_growth = sum(
        tables.get(name, {}).get("totalBytesDelta", 0) for name in PERMANENT_DATASETS
    )
    protected_growth = sum(
        tables.get(name, {}).get("totalBytesDelta", 0) for name in PROTECTED_DATASETS
    )

    scale_day = SECONDS_PER_DAY / duration
    scale_hour = 3600.0 / duration
    return {
        "durationSeconds": duration,
        "tables": tables,
        "filesystemBytesDelta": fs_growth,
        "filesystemBytesPerDay": fs_growth * scale_day,
        "filesystemBytesPerSecond": fs_growth / duration,
        "rawBytesDelta": raw_growth,
        "rawBytesPerDay": raw_growth * scale_day,
        "permanentBytesDelta": permanent_growth,
        "permanentBytesPerDay": permanent_growth * scale_day,
        "protectedBytesDelta": protected_growth,
        "protectedBytesPerDay": protected_growth * scale_day,
        "mongoBytesDelta": mongo_growth,
        "mongoBytesPerDay": mongo_growth * scale_day,
        "walBytes": wal_bytes,
        "walBytesPerHour": wal_bytes * scale_hour,
        "tempBytesDelta": _positive_delta(
            end_snapshot["postgres"]["tempBytesCumulative"],
            start_snapshot["postgres"]["tempBytesCumulative"],
        ),
        "rawChunkDistributionEnd": end_snapshot["postgres"]["rawChunkDistribution"],
    }


def start_measurement(dsn, storage_path, storage_domain, measurement_class, source_profile):
    if measurement_class not in ("STEADY", "EXTENDED", "BURST"):
        raise ValueError("invalid measurement class")
    if not isinstance(source_profile, dict) or not source_profile:
        raise ValueError("source profile is required")
    snapshot = capture_snapshot(dsn, storage_path)
    run_id = uuid.uuid4()
    with psycopg.connect(dsn) as conn:
        existing = conn.execute(
            """
            SELECT measurement_run_id
            FROM telemetry_capacity_measurement_runs
            WHERE storage_domain=%s
              AND measurement_class=%s
              AND status='RUNNING'
            """,
            (storage_domain, measurement_class),
        ).fetchone()
        if existing:
            raise CapacityError("measurement class already running")
        conn.execute(
            """
            INSERT INTO telemetry_capacity_measurement_runs (
              measurement_run_id, storage_domain, measurement_class,
              status, source_profile, start_snapshot
            ) VALUES (%s,%s,%s,'RUNNING',%s,%s)
            """,
            (
                run_id,
                storage_domain,
                measurement_class,
                Jsonb(source_profile),
                Jsonb(snapshot),
            ),
        )
    return {
        "measurementRunId": str(run_id),
        "measurementClass": measurement_class,
        "startedAt": snapshot["capturedAt"],
        "filesystemCapacityBytes": snapshot["filesystem"]["totalBytes"],
    }


def finish_measurement(dsn, storage_path, run_id):
    end_snapshot = capture_snapshot(dsn, storage_path)
    with psycopg.connect(dsn) as conn:
        row = conn.execute(
            """
            SELECT status, start_snapshot
            FROM telemetry_capacity_measurement_runs
            WHERE measurement_run_id=%s
            FOR UPDATE
            """,
            (run_id,),
        ).fetchone()
        if not row:
            raise ValueError("measurement run not found")
        if row[0] != "RUNNING":
            raise CapacityError("measurement is not running")
        derived = derive_measurement(conn, row[1], end_snapshot)
        conn.execute(
            """
            UPDATE telemetry_capacity_measurement_runs
            SET status='COMPLETED',
              end_snapshot=%s,
              derived=%s,
              completed_at=NOW(),
              updated_at=NOW()
            WHERE measurement_run_id=%s
            """,
            (Jsonb(end_snapshot), Jsonb(derived), run_id),
        )
    return {
        "measurementRunId": str(run_id),
        "status": "COMPLETED",
        "derived": derived,
    }


def _latest_completed_measurements(conn, storage_domain):
    rows = conn.execute(
        """
        SELECT DISTINCT ON (measurement_class)
          measurement_run_id, measurement_class, source_profile,
          start_snapshot, end_snapshot, derived, completed_at
        FROM telemetry_capacity_measurement_runs
        WHERE storage_domain=%s AND status='COMPLETED'
        ORDER BY measurement_class, completed_at DESC
        """,
        (storage_domain,),
    ).fetchall()
    result = {}
    for row in rows:
        result[row[1]] = {
            "measurementRunId": str(row[0]),
            "measurementClass": row[1],
            "sourceProfile": row[2],
            "startSnapshot": row[3],
            "endSnapshot": row[4],
            "derived": row[5],
            "completedAt": row[6].isoformat() if row[6] else None,
        }
    return result


def _require_number(obj, key, minimum=0, strictly_positive=False):
    value = obj.get(key)
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise CapacityError(f"{key} must be numeric")
    value = float(value)
    if not math.isfinite(value):
        raise CapacityError(f"{key} must be finite")
    if strictly_positive and value <= minimum:
        raise CapacityError(f"{key} must be > {minimum}")
    if not strictly_positive and value < minimum:
        raise CapacityError(f"{key} must be >= {minimum}")
    return value


def _current_sizes(snapshot, names):
    return sum(
        int(snapshot["postgres"]["tables"].get(name, {}).get("totalBytes", 0))
        for name in names
    )


def _candidate_row(capacity_bytes, non_raw, permanent_future, target_free, raw_per_day):
    available = capacity_bytes - non_raw - permanent_future - target_free
    days = (
        math.floor(available / raw_per_day)
        if available > 0 and raw_per_day > 0
        else 0
    )
    return {
        "capacityBytes": int(capacity_bytes),
        "rawAvailableBytes": int(max(0, available)),
        "rawGuaranteedDays": int(max(0, days)),
    }


def build_profile(
    dsn,
    storage_domain,
    permanent_history_horizon_years,
    minimum_raw_days,
    source_capture_retention_days,
    safety_factor,
    reserves,
):
    horizon = float(permanent_history_horizon_years)
    raw_days = float(minimum_raw_days)
    capture_days = float(source_capture_retention_days)
    factor = float(safety_factor)
    if horizon <= 0 or raw_days < 0 or capture_days < 0 or factor < 1:
        raise CapacityError("invalid horizon/raw/capture/safety inputs")
    if not isinstance(reserves, dict):
        raise CapacityError("reserves object is required")

    with psycopg.connect(dsn) as conn:
        measurements = _latest_completed_measurements(conn, storage_domain)
        missing = [
            klass for klass in ("STEADY", "EXTENDED", "BURST")
            if klass not in measurements
        ]
        if missing:
            raise CapacityError("missing completed measurements: " + ",".join(missing))

        steady = measurements["STEADY"]
        if float(steady["derived"]["durationSeconds"]) < SECONDS_PER_DAY:
            raise CapacityError("STEADY measurement must cover at least 24 hours")

        capacities = {
            int(item["endSnapshot"]["filesystem"]["totalBytes"])
            for item in measurements.values()
        }
        if len(capacities) != 1:
            raise CapacityError("measurement filesystem capacity changed")
        filesystem_capacity = capacities.pop()
        latest = max(
            measurements.values(),
            key=lambda item: item["completedAt"] or "",
        )
        latest_snapshot = latest["endSnapshot"]

        raw_per_day = max(
            float(item["derived"].get("rawBytesPerDay", 0.0))
            for item in measurements.values()
        ) * factor
        permanent_per_day = max(
            float(item["derived"].get("permanentBytesPerDay", 0.0))
            for item in measurements.values()
        ) * factor
        mongo_per_day = max(
            float(item["derived"].get("mongoBytesPerDay", 0.0))
            for item in measurements.values()
        ) * factor
        peak_total_per_second = max(
            float(item["derived"].get("filesystemBytesPerSecond", 0.0))
            for item in measurements.values()
        ) * factor
        peak_wal_per_hour = max(
            float(item["derived"].get("walBytesPerHour", 0.0))
            for item in measurements.values()
        ) * factor

        os_docker = _require_number(reserves, "osDockerBytes")
        pg_maint = _require_number(reserves, "pgMaintenanceBytes")
        guardian = _require_number(reserves, "guardianBytes")
        archive_stage = _require_number(reserves, "archiveStageBytes")
        migration = _require_number(reserves, "migrationBytes")
        safety = _require_number(reserves, "safetyBytes")
        hysteresis = _require_number(reserves, "hysteresisBytes", strictly_positive=True)
        wal_hours = _require_number(reserves, "walReserveHours", strictly_positive=True)
        reaction_seconds = _require_number(
            reserves, "reactionSeconds", strictly_positive=True
        )
        critical_reaction_seconds = _require_number(
            reserves, "criticalReactionSeconds", strictly_positive=True
        )
        burst_multiplier = _require_number(
            reserves, "burstMultiplier", minimum=1
        )
        max_chunks = int(_require_number(
            reserves, "maxChunksPerCycle", strictly_positive=True
        ))
        max_reclaim = int(_require_number(
            reserves, "maxReclaimBytesPerCycle", strictly_positive=True
        ))
        check_interval = int(_require_number(
            reserves, "checkIntervalSeconds", strictly_positive=True
        ))
        drift_multiplier = _require_number(
            reserves, "driftToleranceMultiplier", minimum=1
        )
        drift_window = int(_require_number(
            reserves, "driftWindowSeconds", strictly_positive=True
        ))
        drift_observation_interval = int(_require_number(
            reserves, "driftObservationIntervalSeconds", strictly_positive=True
        ))
        if drift_observation_interval > drift_window:
            raise CapacityError(
                "driftObservationIntervalSeconds must be <= driftWindowSeconds"
            )
        allow_emergency_breach = reserves.get("allowEmergencyRawWindowBreach")
        if not isinstance(allow_emergency_breach, bool):
            raise CapacityError("allowEmergencyRawWindowBreach must be boolean")

        r_wal = peak_wal_per_hour * wal_hours
        r_ingest = peak_total_per_second * reaction_seconds * burst_multiplier
        r_critical_ingest = (
            peak_total_per_second
            * critical_reaction_seconds
            * burst_multiplier
        )

        f_emergency = os_docker + pg_maint + r_wal + r_critical_ingest + safety
        f_high = f_emergency + guardian + archive_stage + r_ingest
        f_target = f_high + hysteresis
        if not (f_target > f_high > f_emergency >= 0):
            raise CapacityError("derived free-space reserve order is invalid")

        emergency_pct = 100.0 * (1.0 - f_emergency / filesystem_capacity)
        high_pct = 100.0 * (1.0 - f_high / filesystem_capacity)
        low_pct = 100.0 * (1.0 - f_target / filesystem_capacity)
        if not (0 <= low_pct < high_pct < emergency_pct < 100):
            raise CapacityError("derived water percentages do not fit filesystem")

        current_permanent = _current_sizes(latest_snapshot, PERMANENT_DATASETS)
        permanent_future = (
            current_permanent
            + permanent_per_day * DAYS_PER_YEAR * horizon
        )
        industrial_now = _current_sizes(latest_snapshot, PROTECTED_DATASETS)
        mongo_now = int(latest_snapshot["mongo"]["totalBytes"])
        mongo_retention = max(
            mongo_now,
            mongo_per_day * capture_days,
        )
        protected_now = industrial_now + mongo_retention

        d_raw_min = raw_per_day * raw_days
        non_raw = protected_now
        required = permanent_future + protected_now + d_raw_min + f_target
        feasible = required <= filesystem_capacity

        candidate_rows = [
            _candidate_row(
                capacity,
                non_raw,
                permanent_future,
                f_target,
                raw_per_day,
            )
            for capacity in (200_000_000_000, 500_000_000_000, 1_000_000_000_000)
        ]
        actual_candidate = _candidate_row(
            filesystem_capacity,
            non_raw,
            permanent_future,
            f_target,
            raw_per_day,
        )

        profile_id = uuid.uuid4()
        thresholds = {
            "lowWaterPercent": low_pct,
            "highWaterPercent": high_pct,
            "emergencyWaterPercent": emergency_pct,
            "targetFreeBytes": int(math.ceil(f_target)),
            "minFreeBytes": int(math.ceil(f_high)),
            "emergencyMinFreeBytes": int(math.ceil(f_emergency)),
            "maxChunksPerCycle": max_chunks,
            "maxReclaimBytesPerCycle": max_reclaim,
            "checkIntervalSeconds": check_interval,
            "allowEmergencyRawWindowBreach": allow_emergency_breach,
        }
        calculation = {
            "certifiedRawBytesPerDay": raw_per_day,
            "permanentBytesPerDay": permanent_per_day,
            "permanentBytesPerYear": permanent_per_day * DAYS_PER_YEAR,
            "mongoBytesPerDay": mongo_per_day,
            "peakFilesystemGrowthBytesPerSecond": peak_total_per_second,
            "peakWalBytesPerHour": peak_wal_per_hour,
            "currentPermanentBytes": current_permanent,
            "permanentFutureBytes": permanent_future,
            "protectedCurrentAndCaptureRetentionBytes": protected_now,
            "minimumRawBytes": d_raw_min,
            "requiredBytes": required,
            "capacityFeasible": feasible,
            "actualDisk": actual_candidate,
            "candidateDisks": candidate_rows,
            "reserves": {
                "osDockerBytes": os_docker,
                "pgMaintenanceBytes": pg_maint,
                "walBytes": r_wal,
                "ingestBytes": r_ingest,
                "criticalIngestBytes": r_critical_ingest,
                "guardianBytes": guardian,
                "archiveStageBytes": archive_stage,
                "migrationBytes": migration,
                "safetyBytes": safety,
                "hysteresisBytes": hysteresis,
            },
        }
        assumptions = {
            "safetyFactor": factor,
            "sourceCaptureRetentionDays": capture_days,
            "driftToleranceMultiplier": drift_multiplier,
            "driftWindowSeconds": drift_window,
            "driftObservationIntervalSeconds": drift_observation_interval,
            "extendedPreferredSevenDaysSatisfied": (
                float(measurements["EXTENDED"]["derived"]["durationSeconds"])
                >= 7 * SECONDS_PER_DAY
            ),
            "clientBaseline": {
                "cpu": "4 vCPU",
                "ram": "16 GB",
                "storage": "200 GB SSD expandable",
                "tiers": ["200 GB", "500 GB", "1 TB"],
            },
        }

        conn.execute(
            """
            INSERT INTO telemetry_capacity_profiles (
              capacity_profile_id, storage_domain, status,
              filesystem_capacity_bytes,
              permanent_history_horizon_years,
              minimum_raw_window_seconds,
              thresholds, measurements, assumptions, calculation
            ) VALUES (
              %s,%s,'DRAFT',%s,%s,%s,%s,%s,%s,%s
            )
            """,
            (
                profile_id,
                storage_domain,
                filesystem_capacity,
                horizon,
                int(raw_days * SECONDS_PER_DAY),
                Jsonb(thresholds),
                Jsonb(
                    {
                        key: {
                            "measurementRunId": value["measurementRunId"],
                            "measurementClass": value["measurementClass"],
                            "completedAt": value["completedAt"],
                            "durationSeconds": value["derived"]["durationSeconds"],
                        }
                        for key, value in measurements.items()
                    }
                ),
                Jsonb(assumptions),
                Jsonb(calculation),
            ),
        )

    return {
        "capacityProfileId": str(profile_id),
        "status": "DRAFT",
        "filesystemCapacityBytes": filesystem_capacity,
        "capacityFeasible": feasible,
        "thresholds": thresholds,
        "calculation": calculation,
        "assumptions": assumptions,
    }


def approve_profile(dsn, profile_id, approved_by, approval_ref):
    if not approved_by or not approval_ref:
        raise ValueError("approved_by and approval_ref are required")
    with psycopg.connect(dsn) as conn:
        row = conn.execute(
            """
            SELECT storage_domain, status, calculation, thresholds
            FROM telemetry_capacity_profiles
            WHERE capacity_profile_id=%s
            FOR UPDATE
            """,
            (profile_id,),
        ).fetchone()
        if not row:
            raise ValueError("capacity profile not found")
        if row[1] != "DRAFT":
            raise CapacityError("only DRAFT capacity profile can be approved")
        calculation = row[2] or {}
        if calculation.get("capacityFeasible") is not True:
            raise CapacityError("capacity profile is not feasible")
        thresholds = row[3] or {}
        required = (
            "lowWaterPercent",
            "highWaterPercent",
            "emergencyWaterPercent",
            "targetFreeBytes",
            "minFreeBytes",
            "emergencyMinFreeBytes",
        )
        if any(key not in thresholds for key in required):
            raise CapacityError("capacity profile thresholds incomplete")
        existing = conn.execute(
            """
            SELECT capacity_profile_id
            FROM telemetry_capacity_profiles
            WHERE storage_domain=%s AND status='APPROVED'
            FOR UPDATE
            """,
            (row[0],),
        ).fetchone()
        if existing:
            raise CapacityError(
                "an APPROVED profile already exists; revoke it explicitly before replacement"
            )
        conn.execute(
            """
            UPDATE telemetry_capacity_profiles
            SET status='APPROVED', approved_by=%s, approval_ref=%s,
              approved_at=NOW(), updated_at=NOW()
            WHERE capacity_profile_id=%s
            """,
            (approved_by, approval_ref, profile_id),
        )
    return {
        "capacityProfileId": str(profile_id),
        "status": "APPROVED",
        "approvedBy": approved_by,
        "approvalRef": approval_ref,
    }


def revoke_profile(dsn, profile_id, actor, reason):
    if not actor or not reason:
        raise ValueError("actor and reason are required")
    with psycopg.connect(dsn) as conn:
        row = conn.execute(
            """
            SELECT status, assumptions
            FROM telemetry_capacity_profiles
            WHERE capacity_profile_id=%s
            FOR UPDATE
            """,
            (profile_id,),
        ).fetchone()
        if not row:
            raise ValueError("capacity profile not found")
        assumptions = dict(row[1] or {})
        assumptions["revokedBy"] = actor
        assumptions["revokedReason"] = reason
        assumptions["revokedAt"] = utcnow().isoformat()
        conn.execute(
            """
            UPDATE telemetry_capacity_profiles
            SET status='REVOKED', assumptions=%s, updated_at=NOW()
            WHERE capacity_profile_id=%s
            """,
            (Jsonb(assumptions), profile_id),
        )
    return {"capacityProfileId": str(profile_id), "status": "REVOKED"}


def observe_drift(dsn, storage_path, storage_domain):
    snapshot = capture_snapshot(dsn, storage_path)
    observation_id = uuid.uuid4()
    with psycopg.connect(dsn) as conn:
        profile = conn.execute(
            """
            SELECT capacity_profile_id, status, calculation, assumptions
            FROM telemetry_capacity_profiles
            WHERE storage_domain=%s AND status='APPROVED'
            ORDER BY approved_at DESC
            LIMIT 1
            """,
            (storage_domain,),
        ).fetchone()
        profile_id = profile[0] if profile else None
        conn.execute(
            """
            INSERT INTO telemetry_capacity_observations (
              observation_id, storage_domain, capacity_profile_id, snapshot
            ) VALUES (%s,%s,%s,%s)
            """,
            (observation_id, storage_domain, profile_id, Jsonb(snapshot)),
        )
        if not profile:
            return {
                "observationId": str(observation_id),
                "status": "NO_APPROVED_PROFILE",
                "snapshot": snapshot,
            }

        assumptions = profile[3] or {}
        calculation = profile[2] or {}
        window = int(assumptions.get("driftWindowSeconds", 0))
        multiplier = float(assumptions.get("driftToleranceMultiplier", 0))
        certified_daily = float(
            calculation.get("peakFilesystemGrowthBytesPerSecond", 0)
        ) * SECONDS_PER_DAY
        if window <= 0 or multiplier < 1 or certified_daily <= 0:
            raise CapacityError("approved profile drift assumptions are incomplete")

        previous = conn.execute(
            """
            SELECT snapshot, observed_at
            FROM telemetry_capacity_observations
            WHERE storage_domain=%s
              AND capacity_profile_id=%s
              AND observation_id<>%s
              AND observed_at <= NOW() - (%s * INTERVAL '1 second')
            ORDER BY observed_at DESC
            LIMIT 1
            """,
            (storage_domain, profile_id, observation_id, window),
        ).fetchone()
        if not previous:
            return {
                "observationId": str(observation_id),
                "status": "INSUFFICIENT_DRIFT_WINDOW",
                "snapshot": snapshot,
            }

        previous_snapshot = previous[0]
        elapsed = (
            datetime.fromisoformat(snapshot["capturedAt"])
            - datetime.fromisoformat(previous_snapshot["capturedAt"])
        ).total_seconds()
        growth = _positive_delta(
            snapshot["filesystem"]["usedBytes"],
            previous_snapshot["filesystem"]["usedBytes"],
        )
        observed_daily = growth * SECONDS_PER_DAY / elapsed if elapsed > 0 else 0.0
        limit = certified_daily * multiplier
        drifted = observed_daily > limit
        if drifted:
            conn.execute(
                """
                UPDATE telemetry_capacity_profiles
                SET status='DRIFTED', updated_at=NOW()
                WHERE capacity_profile_id=%s
                """,
                (profile_id,),
            )
    return {
        "observationId": str(observation_id),
        "status": "DRIFTED" if drifted else "WITHIN_PROFILE",
        "observedFilesystemBytesPerDay": observed_daily,
        "driftLimitBytesPerDay": limit,
    }


def observe_if_due(dsn, storage_path, storage_domain):
    with psycopg.connect(dsn) as conn:
        row = conn.execute(
            """
            SELECT capacity_profile_id, assumptions,
              (
                SELECT max(observed_at)
                FROM telemetry_capacity_observations o
                WHERE o.storage_domain=p.storage_domain
                  AND o.capacity_profile_id=p.capacity_profile_id
              ) AS last_observed_at
            FROM telemetry_capacity_profiles p
            WHERE p.storage_domain=%s AND p.status='APPROVED'
            ORDER BY p.approved_at DESC
            LIMIT 1
            """,
            (storage_domain,),
        ).fetchone()
    if not row:
        return {"status": "NO_APPROVED_PROFILE"}
    assumptions = row[1] or {}
    interval = int(assumptions.get("driftObservationIntervalSeconds", 0))
    if interval <= 0:
        raise CapacityError("approved profile drift observation interval missing")
    if row[2] is not None:
        elapsed = (utcnow() - row[2]).total_seconds()
        if elapsed < interval:
            return {
                "status": "NOT_DUE",
                "capacityProfileId": str(row[0]),
                "secondsUntilDue": max(0, interval - elapsed),
            }
    return observe_drift(dsn, storage_path, storage_domain)


def load_json_arg(value):
    if value.startswith("@"):
        return json.loads(open(value[1:], "r", encoding="utf-8").read())
    return json.loads(value)


def parser():
    root = argparse.ArgumentParser()
    sub = root.add_subparsers(dest="command", required=True)

    start = sub.add_parser("start")
    start.add_argument("--class", dest="measurement_class", required=True)
    start.add_argument("--source-profile", required=True)

    finish = sub.add_parser("finish")
    finish.add_argument("--measurement-run-id", required=True)

    build = sub.add_parser("build-profile")
    build.add_argument("--history-horizon-years", type=float, required=True)
    build.add_argument("--minimum-raw-days", type=float, required=True)
    build.add_argument("--source-capture-retention-days", type=float, required=True)
    build.add_argument("--safety-factor", type=float, required=True)
    build.add_argument("--reserves", required=True)

    approve = sub.add_parser("approve")
    approve.add_argument("--capacity-profile-id", required=True)
    approve.add_argument("--approved-by", required=True)
    approve.add_argument("--approval-ref", required=True)

    revoke = sub.add_parser("revoke")
    revoke.add_argument("--capacity-profile-id", required=True)
    revoke.add_argument("--actor", required=True)
    revoke.add_argument("--reason", required=True)

    sub.add_parser("observe")
    return root


def main():
    args = parser().parse_args()
    dsn = os.environ["TIMESCALE_DSN"]
    storage_path = os.environ["GUARDIAN_STORAGE_PATH"]
    storage_domain = os.getenv(
        "GUARDIAN_STORAGE_DOMAIN", "timescale-primary"
    ).strip()

    if args.command == "start":
        result = start_measurement(
            dsn,
            storage_path,
            storage_domain,
            args.measurement_class.upper(),
            load_json_arg(args.source_profile),
        )
    elif args.command == "finish":
        result = finish_measurement(
            dsn,
            storage_path,
            uuid.UUID(args.measurement_run_id),
        )
    elif args.command == "build-profile":
        result = build_profile(
            dsn,
            storage_domain,
            args.history_horizon_years,
            args.minimum_raw_days,
            args.source_capture_retention_days,
            args.safety_factor,
            load_json_arg(args.reserves),
        )
    elif args.command == "approve":
        result = approve_profile(
            dsn,
            uuid.UUID(args.capacity_profile_id),
            args.approved_by,
            args.approval_ref,
        )
    elif args.command == "revoke":
        result = revoke_profile(
            dsn,
            uuid.UUID(args.capacity_profile_id),
            args.actor,
            args.reason,
        )
    else:
        result = observe_drift(dsn, storage_path, storage_domain)

    print(json.dumps(result, sort_keys=True, default=str))


if __name__ == "__main__":
    main()
