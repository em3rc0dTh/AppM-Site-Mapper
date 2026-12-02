from industrial import insert_industrial, query_industrial
from canonical import CanonicalConflict, project_canonical_sample, query_current_samples, upsert_current_state
from history_router import (
    HistoryQueryError,
    parse_range,
    query_history as query_canonical_history,
    query_history_legacy_aggregate,
    record_watermark,
)
from rollups import advance_lifecycle, materialize_coarse, materialize_hourly
from lifecycle import (
    LifecycleConflict,
    archive_committed as lifecycle_archive_committed,
    audit_safety as audit_lifecycle_safety,
    freeze_range as freeze_lifecycle_range,
    mark_retirement_ready,
)
from acceptance import (
    AcceptanceConflict,
    add_artifact as acceptance_add_artifact,
    authorize_guardian as acceptance_authorize_guardian,
    finalize_run as acceptance_finalize_run,
    record_gate as acceptance_record_gate,
    revoke_authorization as acceptance_revoke_authorization,
    start_run as acceptance_start_run,
)
from migration import (
    MigrationConflict,
    backfill_hourly,
    complete_run,
    compose_permanent_tiers,
    freeze_verified_hourly,
    get_run,
    reconstruct_legacy_intervals,
    seed_current_state,
    seed_energy_baselines,
    start_run,
    transition_mode,
)
import hmac
import hashlib
import math
import json
import os
from pathlib import Path
from datetime import datetime
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

import psycopg
from psycopg.types.json import Jsonb

WINDOWS = {
    "24h": ("24 hours", "5 minutes"),
    "7d": ("7 days", "30 minutes"),
    "15d": ("15 days", "1 hour"),
    "1M": ("30 days", "2 hours"),
}

DSN = os.environ["TIMESCALE_DSN"]
HOST = os.getenv("STORE_HOST", "0.0.0.0")
PORT = int(os.getenv("STORE_PORT", "8080"))
MAX_BODY = 2_000_000
MAX_READINGS = 256
ACCESS_TOKEN = os.getenv("TELEMETRY_STORE_TOKEN", "").strip()
if os.getenv("STORE_ENV") == "production" and len(ACCESS_TOKEN) < 32:
    raise RuntimeError("Production telemetry store requires TELEMETRY_STORE_TOKEN (>=32 chars)")


PRIMARY_READ_MODES = {"NEW_READ_PRIMARY", "RETENTION_ELIGIBLE"}


def telemetry_read_mode():
    """Return the latest migration read mode.

    No migration run means legacy reads. This keeps rollout additive until P5
    explicitly authorizes NEW_READ_PRIMARY.
    """
    with psycopg.connect(DSN) as conn:
        row = conn.execute(
            """
            SELECT mode
            FROM telemetry_migration_runs
            WHERE status IN ('RUNNING','COMPLETED')
            ORDER BY started_at DESC, updated_at DESC
            LIMIT 1
            """,
            (),
        ).fetchone()
    return row[0] if row else "LEGACY_ONLY"


def canonical_reads_primary():
    return telemetry_read_mode() in PRIMARY_READ_MODES


def record(value):
    return value if isinstance(value, dict) else None


def text_value(value):
    return value.strip() if isinstance(value, str) and value.strip() else None


def number_value(value):
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return float(value)
    return None


def timestamp(value):
    if not isinstance(value, str):
        return None
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None


def insert_samples(payload):
    body = record(payload)
    if body is None:
        raise ValueError("invalid payload")

    source_identity = text_value(body.get("sourceIdentity"))
    device_id = text_value(body.get("deviceId"))
    received_at = timestamp(body.get("receivedAt"))
    message_id = text_value(body.get("messageId"))
    readings = body.get("readings")

    if not source_identity or not device_id or received_at is None or not isinstance(readings, list):
        raise ValueError("invalid sample envelope")
    if len(readings) > MAX_READINGS:
        raise ValueError("too many readings")

    rows = []
    for item in readings:
        reading = record(item)
        if reading is None:
            raise ValueError("invalid reading")

        observed_at = timestamp(reading.get("observedAt"))
        shelf_id = text_value(reading.get("shelfId"))
        frame_id = text_value(reading.get("frameId"))
        panel_id = text_value(reading.get("panelId"))
        breaker_id = text_value(reading.get("breakerId"))
        raw_point_id = text_value(reading.get("rawPointId"))
        state = text_value(reading.get("state"))
        voltage_v = number_value(reading.get("voltageV"))
        current_a = number_value(reading.get("currentA"))
        raw_current_a = number_value(reading.get("rawCurrentA"))
        current_calibration_factor = number_value(reading.get("currentCalibrationFactor"))
        current_calibration_version = text_value(reading.get("currentCalibrationVersion"))
        power_w = number_value(reading.get("powerW"))
        energy_kwh = number_value(reading.get("energyKwh"))

        if (
            observed_at is None
            or not shelf_id
            or not frame_id
            or not panel_id
            or not breaker_id
            or not raw_point_id
        ):
            raise ValueError("invalid reading identity")

        if all(value is None for value in (voltage_v, current_a, power_w, energy_kwh)):
            continue

        rows.append(
            (
                observed_at,
                received_at,
                source_identity,
                device_id,
                shelf_id,
                frame_id,
                panel_id,
                breaker_id,
                raw_point_id,
                message_id,
                state,
                voltage_v,
                current_a,
                raw_current_a,
                current_calibration_factor,
                current_calibration_version,
                power_w,
                energy_kwh,
            )
        )

    if not rows:
        return 0

    sql = """
    INSERT INTO telemetry_samples (
      observed_at,
      received_at,
      source_identity,
      device_id,
      shelf_id,
      frame_id,
      panel_id,
      breaker_id,
      raw_point_id,
      message_id,
      state,
      voltage_v,
      current_a,
      raw_current_a,
      current_calibration_factor,
      current_calibration_version,
      power_w,
      energy_kwh
    ) VALUES (
      %s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s
    )
    ON CONFLICT DO NOTHING
    """

    with psycopg.connect(DSN, autocommit=True) as conn:
        with conn.cursor() as cur:
            cur.executemany(sql, rows)
        record_watermark(conn, min(row[0] for row in rows))
        record_watermark(conn, max(row[0] for row in rows))

    return len(rows)


def insert_entity_sample(sample):
    if not isinstance(sample, dict):
        raise ValueError("invalid entity sample")
    target_id = text_value(sample.get("targetId"))
    target_type = sample.get("targetType")
    source = text_value(sample.get("sourceIdentity"))
    binding = text_value(sample.get("bindingId"))
    received = timestamp(sample.get("receivedAt"))
    if (not target_id or target_type not in ("DEVICE", "EQUIPMENT", "ACCESS_PORT")
            or not source or not binding or received is None or received.tzinfo is None
            or not isinstance(sample.get("reported"), dict)):
        raise ValueError("invalid entity identity")
    with psycopg.connect(DSN) as conn:
        conn.execute("""INSERT INTO telemetry_entity_samples
          (target_id, target_type, source_identity, binding_id, received_at, sample)
          VALUES (%s,%s,%s,%s,%s,%s) ON CONFLICT DO NOTHING""",
          (target_id, target_type, source, binding, received, Jsonb(sample)))
        upsert_current_state(conn, sample)
        record_watermark(conn, received, "telemetry_entity_samples")
    return 1



class SnmpBatchConflict(Exception):
    pass


class SnmpBatchOutOfOrder(Exception):
    pass


def snmp_feed_power_w(normalized):
    current = normalized.get("currentA")
    voltage = normalized.get("voltageV")
    if current is None or voltage is None:
        return None
    return float(current["value"]) * abs(float(voltage["value"]))


def update_existing_snmp_energy_state(conn, target_id, source_identity, received_at, normalized):
    """Advance an already-seeded durable energy accumulator in the SNMP batch transaction."""
    row = conn.execute("""
      SELECT last_received_at, last_power_w, energy_kwh,
        covered_seconds, integrated_intervals
      FROM snmp_feed_energy_state
      WHERE target_id = %s AND source_identity = %s
      FOR UPDATE
    """, (target_id, source_identity)).fetchone()
    if row is None or received_at <= row[0]:
        return

    power_w = snmp_feed_power_w(normalized)
    energy_kwh = float(row[2])
    covered_seconds = float(row[3])
    intervals = int(row[4])
    delta_seconds = (received_at - row[0]).total_seconds()
    if (
        row[1] is not None and power_w is not None
        and 0 < delta_seconds <= 120
    ):
        energy_kwh += (float(row[1]) + power_w) / 2 * delta_seconds / 3600000.0
        covered_seconds += delta_seconds
        intervals += 1

    conn.execute("""
      UPDATE snmp_feed_energy_state
      SET last_received_at = %s, last_power_w = %s, energy_kwh = %s,
        covered_seconds = %s, integrated_intervals = %s, updated_at = NOW()
      WHERE target_id = %s AND source_identity = %s
    """, (
        received_at, power_w, energy_kwh, covered_seconds, intervals,
        target_id, source_identity,
    ))


def insert_snmp_batch(payload):
    """Serialize one controller's whole poll in durable storage.

    The source row lock works across workers/Next.js replicas; all samples and
    the monotonic cursor commit or roll back in a single PostgreSQL transaction.
    """
    body = record(payload)
    if body is None:
        raise ValueError("invalid SNMP batch")
    source = text_value(body.get("sourceIdentity"))
    observed = timestamp(body.get("observedAt"))
    samples = body.get("samples")
    if (
        not source or len(source) > 120 or observed is None or observed.tzinfo is None
        or not isinstance(samples, list) or not 1 <= len(samples) <= 64
    ):
        raise ValueError("invalid SNMP batch envelope")

    checked = []
    seen = set()
    for sample in samples:
        s = record(sample)
        if (
            s is None or s.get("protocol") != "SNMP"
            or s.get("targetType") != "ACCESS_PORT"
            or s.get("entityKind") != "ACCESS_PORT"
            or s.get("sourceIdentity") != source
            or timestamp(s.get("sourceObservedAt")) != observed
        ):
            raise ValueError("invalid SNMP sample source")
        target = text_value(s.get("targetId"))
        binding = text_value(s.get("bindingId"))
        received = timestamp(s.get("receivedAt"))
        readings = record(s.get("reported"))
        if (
            not target or not binding or not received or received.tzinfo is None
            or readings is None or not 1 <= len(readings) <= 2
            or set(readings) - {"currentA", "voltageV"}
            or target in seen
        ):
            raise ValueError("invalid SNMP sample identity")
        seen.add(target)
        normalized = {}
        for metric, point in readings.items():
            r = record(point)
            if r is None or set(r) != {"oid", "value", "unit", "observedAt"}:
                raise ValueError("invalid SNMP reading")
            value = number_value(r.get("value"))
            if (
                value is None or not math.isfinite(value)
                or not text_value(r.get("oid"))
                or r.get("unit") != ("A" if metric == "currentA" else "V")
                or timestamp(r.get("observedAt")) != observed
                or (metric == "currentA" and value < 0)
            ):
                raise ValueError("invalid SNMP metric")
            normalized[metric] = {
                "oid": r["oid"], "value": value,
                "unit": r["unit"], "observedAt": observed.isoformat(),
            }
        checked.append((target, binding, received, s, normalized))

    checked.sort(key=lambda entry: entry[0])
    canonical = [{
        "targetId": target, "bindingId": binding, "reported": normalized
    } for target, binding, _, _, normalized in checked]
    digest = hashlib.sha256(
        json.dumps(canonical, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()
    ).hexdigest()

    with psycopg.connect(DSN) as conn:
        # The unique source row serializes first-ever writes as well as existing
        # rows. A crashed transaction releases its lock and rolls back all data.
        conn.execute("""
          INSERT INTO snmp_source_progress (source_identity, last_observed_at)
          VALUES (%s, 'epoch'::timestamptz) ON CONFLICT DO NOTHING
        """, (source,))
        cursor = conn.execute("""
          SELECT last_observed_at FROM snmp_source_progress
          WHERE source_identity = %s FOR UPDATE
        """, (source,)).fetchone()
        previous = conn.execute("""
          SELECT payload_hash FROM snmp_ingest_batches
          WHERE source_identity = %s AND observed_at = %s
        """, (source, observed)).fetchone()
        if previous is not None:
            if previous[0] != digest:
                raise SnmpBatchConflict("SNMP_BATCH_TAMPERED")
            return {"status": "already_committed", "acceptedFeeds": len(checked)}
        if observed <= cursor[0]:
            raise SnmpBatchOutOfOrder("OUT_OF_ORDER_SNMP_SAMPLE")
        for target, binding, received, sample, normalized in checked:
            conn.execute("""
              INSERT INTO telemetry_entity_samples
                (target_id, target_type, source_identity, binding_id, received_at, sample)
              VALUES (%s, 'ACCESS_PORT', %s, %s, %s, %s)
            """, (target, source, binding, received, Jsonb(sample)))
            upsert_current_state(conn, sample)
            record_watermark(conn, received, "telemetry_entity_samples")
            update_existing_snmp_energy_state(
                conn, target, source, received, normalized
            )
        conn.execute("""
          INSERT INTO snmp_ingest_batches
          (source_identity, observed_at, payload_hash, feed_count)
          VALUES (%s, %s, %s, %s)
        """, (source, observed, digest, len(checked)))
        conn.execute("""
          UPDATE snmp_source_progress SET last_observed_at = %s
          WHERE source_identity = %s
        """, (observed, source))
    return {"status": "committed", "acceptedFeeds": len(checked)}


def _query_latest_entity_samples_legacy(target_ids, target_type):
    """Pre-P2 restart recovery used only before the migration read cutover."""
    if not target_ids or len(target_ids) > 64:
        raise ValueError("invalid target ids")
    with psycopg.connect(DSN) as conn:
        rows = conn.execute(
            """SELECT recent.sample
            FROM (SELECT %s::text AS target_type) cfg
            CROSS JOIN unnest(%s::text[]) AS requested(target_id)
            CROSS JOIN LATERAL (
              SELECT s.sample, s.received_at
              FROM telemetry_entity_samples AS s
              WHERE s.target_type = cfg.target_type
                AND s.target_id = requested.target_id
                AND s.received_at >= NOW() - INTERVAL '7 days'
              ORDER BY s.received_at DESC
              LIMIT 4
            ) recent
            ORDER BY recent.received_at ASC""",
            (target_type, target_ids),
        ).fetchall()
    return [row[0] for row in rows]


def query_latest_entity_samples(target_ids, target_type):
    """P5-governed read cutover.

    Before NEW_READ_PRIMARY the legacy bounded scan remains primary. After
    cutover, P2 is the only current-state source and RAW/history is never used
    as a silent fallback.
    """
    if canonical_reads_primary():
        return query_current_samples(DSN, target_ids, target_type)
    return _query_latest_entity_samples_legacy(target_ids, target_type)


def _canonical_history_sample(target_id, target_type, point, ordinal):
    provenance = point.get("provenance") or {}
    source = provenance.get("sourceIdentity") or "CANONICAL"
    bucket_start = point["bucketStart"]
    bucket_end = point["bucketEnd"]
    reported = {}

    for source_key, target_key, unit in (
        ("voltage", "voltageV", "V"),
        ("current", "currentA", "A"),
        ("power", "powerW", "W"),
    ):
        stats = point.get(source_key) or {}
        value = stats.get("avgValue")
        if isinstance(value, (int, float)) and math.isfinite(value):
            reported[target_key] = {
                "value": float(value),
                "unit": unit,
                "observedAt": bucket_start,
            }

    energy = point.get("energy") or {}
    delta = energy.get("energyDeltaKwh")
    if isinstance(delta, (int, float)) and math.isfinite(delta):
        reported["energyDeltaKwh"] = {
            "value": float(delta),
            "unit": "kWh",
            "observedAt": bucket_start,
        }

    return {
        "bindingId": f"canonical-history:{target_id}:{ordinal}",
        "targetId": target_id,
        "targetType": target_type,
        "entityId": target_id,
        "entityKind": target_type,
        "sourceIdentity": source,
        "reported": reported,
        "receivedAt": bucket_end,
        "sourceObservedAt": bucket_start,
        "protocol": "BFDB",
    }


def query_entity_history(target_id, target_type, window):
    if target_type == "EQUIPMENT" and canonical_reads_primary():
        start, end = parse_range({"window": [window]})
        result = query_canonical_history(
            DSN,
            target_id,
            start,
            end,
            "AUTO",
            1000,
        )
        return [
            _canonical_history_sample(target_id, target_type, point, index)
            for index, point in enumerate(result["points"])
        ]

    interval, bucket = WINDOWS[window]
    # Legacy compatibility before P5 read-primary cutover.
    with psycopg.connect(DSN) as conn:
        rows = conn.execute("""SELECT sample FROM (
          SELECT DISTINCT ON (bucket, source_identity, binding_id)
            sample, received_at FROM (
              SELECT sample, received_at, source_identity, binding_id,
                time_bucket(%s::interval, received_at) AS bucket
              FROM telemetry_entity_samples
              WHERE target_id = %s AND target_type = %s
                AND received_at >= NOW() - %s::interval
            ) bucketed
          ORDER BY bucket DESC, source_identity, binding_id, received_at DESC
          LIMIT 1000
        ) recent ORDER BY received_at ASC""", (bucket, target_id, target_type, interval)).fetchall()
    return [row[0] for row in rows]


def _resolve_energy_identities(serial, raw_point_ids):
    """Resolve current BFDB source-point identities to canonical breaker energy identities.

    P2 is preferred so the mapping survives RAW retirement. Recent RAW is a
    pre-cutover/repair fallback only for mapping evidence.
    """
    if not raw_point_ids:
        return {}
    with psycopg.connect(DSN) as conn:
        rows = conn.execute(
            """
            WITH direct AS (
              SELECT cs.sample->>'sourcePointId' AS raw_point_id,
                     cs.target_id AS energy_identity_id,
                     cs.received_at
              FROM telemetry_current_state AS cs
              WHERE cs.source_identity = %s
                AND cs.target_type = 'EQUIPMENT'
                AND cs.sample->>'sourcePointId' IS NOT NULL
            ),
            nested AS (
              SELECT reading->>'rawPointId' AS raw_point_id,
                     reading->>'breakerId' AS energy_identity_id,
                     cs.received_at
              FROM telemetry_current_state AS cs
              CROSS JOIN LATERAL jsonb_array_elements(
                CASE
                  WHEN jsonb_typeof(cs.sample->'breakerReadings') = 'array'
                    THEN cs.sample->'breakerReadings'
                  ELSE '[]'::jsonb
                END
              ) AS reading
              WHERE cs.source_identity = %s
            ),
            raw_fallback AS (
              SELECT raw_point_id,
                     breaker_id AS energy_identity_id,
                     received_at
              FROM telemetry_samples
              WHERE source_identity = %s
                AND raw_point_id = ANY(%s)
                AND breaker_id IS NOT NULL
            ),
            candidates AS (
              SELECT * FROM direct
              UNION ALL
              SELECT * FROM nested
              UNION ALL
              SELECT * FROM raw_fallback
            )
            SELECT DISTINCT ON (raw_point_id)
              raw_point_id, energy_identity_id
            FROM candidates
            WHERE raw_point_id = ANY(%s)
              AND energy_identity_id IS NOT NULL
            ORDER BY raw_point_id, received_at DESC
            """,
            (serial, serial, serial, raw_point_ids, raw_point_ids),
        ).fetchall()
    return {row[0]: row[1] for row in rows}



def query_snmp_feed_series(target_id, source_identity, window):
    """Bucket raw SNMP shunt samples without inferring consumption during outages.

    Two metrics belong to the same persisted AccessPort sample. Power is
    estimated from simultaneously sampled I * abs(V). Energy uses trapezoids
    between actual packets only when separated by <= 120 seconds. Missing
    samples and periods without paired I/V are never interpolated.
    """
    interval, bucket = WINDOWS[window]
    query = """
      WITH observations AS (
        SELECT received_at,
          (sample->'reported'->'currentA'->>'value')::double precision AS current_a,
          (sample->'reported'->'voltageV'->>'value')::double precision AS voltage_v
        FROM telemetry_entity_samples
        WHERE target_id = %s AND target_type = 'ACCESS_PORT'
          AND source_identity = %s
          AND received_at >= NOW() - %s::interval
          AND sample->>'protocol' = 'SNMP'
      ), measured AS (
        SELECT received_at, current_a, voltage_v,
          CASE WHEN current_a >= 0 AND voltage_v IS NOT NULL
            THEN current_a * ABS(voltage_v) ELSE NULL END AS power_w
        FROM observations
      ), intervals AS (
        SELECT received_at, current_a, voltage_v, power_w,
          LAG(received_at) OVER (ORDER BY received_at) AS previous_at,
          LAG(power_w) OVER (ORDER BY received_at) AS previous_power_w
        FROM measured
      ), buckets AS (
        SELECT time_bucket(%s::interval, received_at) AS period,
          MAX(received_at) AS latest_at,
          AVG(current_a) AS current_a,
          AVG(voltage_v) AS voltage_v,
          AVG(power_w) AS power_w,
          COUNT(*) AS sample_count,
          COUNT(power_w) AS paired_count,
          COALESCE(SUM(
            CASE WHEN previous_at IS NOT NULL AND power_w IS NOT NULL
              AND previous_power_w IS NOT NULL
              AND EXTRACT(EPOCH FROM (received_at - previous_at)) > 0
              AND EXTRACT(EPOCH FROM (received_at - previous_at)) <= 120
            THEN (power_w + previous_power_w) / 2 *
              EXTRACT(EPOCH FROM (received_at - previous_at)) / 3600000.0
            ELSE 0 END
          ), 0) AS estimated_energy_kwh,
          COALESCE(SUM(
            CASE WHEN previous_at IS NOT NULL AND power_w IS NOT NULL
              AND previous_power_w IS NOT NULL
              AND EXTRACT(EPOCH FROM (received_at - previous_at)) > 0
              AND EXTRACT(EPOCH FROM (received_at - previous_at)) <= 120
            THEN EXTRACT(EPOCH FROM (received_at - previous_at))
            ELSE 0 END
          ), 0) AS covered_seconds
        FROM intervals GROUP BY period
      )
      SELECT period, latest_at, current_a, voltage_v, power_w,
        CASE WHEN paired_count = 0 THEN NULL ELSE estimated_energy_kwh END,
        covered_seconds, sample_count, paired_count
      FROM buckets ORDER BY period ASC LIMIT 1000
    """
    with psycopg.connect(DSN) as conn:
        rows = conn.execute(query, (target_id, source_identity, interval, bucket)).fetchall()
    return [{
        "bucketAt": row[0].isoformat(), "observedAt": row[1].isoformat(),
        "currentA": row[2], "voltageV": row[3], "powerW": row[4],
        "estimatedEnergyKwh": float(row[5]) if row[5] is not None else None,
        "coveredSeconds": float(row[6]), "sampleCount": row[7],
        "pairedSampleCount": row[8]
    } for row in rows]


def query_snmp_feed_total_energy(target_id, source_identity):
    """Read a durable cumulative Site Mapper energy counter for one SNMP feed.

    Existing installations are backfilled once from retained raw history under
    the same source lock used by SNMP ingestion. Subsequent polls are O(1):
    insert_snmp_batch advances the accumulator transactionally.
    """
    select_state = """
      SELECT last_received_at, energy_kwh, covered_seconds, integrated_intervals
      FROM snmp_feed_energy_state
      WHERE target_id = %s AND source_identity = %s
    """
    with psycopg.connect(DSN) as conn:
        state = conn.execute(select_state, (target_id, source_identity)).fetchone()
        if state is not None:
            return {
                "observedAt": state[0].isoformat(),
                "estimatedEnergyKwh": float(state[1]),
                "coveredSeconds": float(state[2]),
                "integratedIntervals": int(state[3]),
            }

        # Serialize one-time backfill against live ingestion for this controller.
        conn.execute("""
          INSERT INTO snmp_source_progress (source_identity, last_observed_at)
          VALUES (%s, 'epoch'::timestamptz) ON CONFLICT DO NOTHING
        """, (source_identity,))
        conn.execute("""
          SELECT last_observed_at FROM snmp_source_progress
          WHERE source_identity = %s FOR UPDATE
        """, (source_identity,)).fetchone()

        state = conn.execute(select_state, (target_id, source_identity)).fetchone()
        if state is not None:
            return {
                "observedAt": state[0].isoformat(),
                "estimatedEnergyKwh": float(state[1]),
                "coveredSeconds": float(state[2]),
                "integratedIntervals": int(state[3]),
            }

        row = conn.execute("""
          WITH observations AS (
            SELECT received_at,
              (sample->'reported'->'currentA'->>'value')::double precision AS current_a,
              (sample->'reported'->'voltageV'->>'value')::double precision AS voltage_v
            FROM telemetry_entity_samples
            WHERE target_id = %s AND target_type = 'ACCESS_PORT'
              AND source_identity = %s
              AND sample->>'protocol' = 'SNMP'
          ), measured AS (
            SELECT received_at,
              CASE WHEN current_a >= 0 AND voltage_v IS NOT NULL
                THEN current_a * ABS(voltage_v) ELSE NULL END AS power_w
            FROM observations
          ), intervals AS (
            SELECT received_at, power_w,
              LAG(received_at) OVER (ORDER BY received_at) AS previous_at,
              LAG(power_w) OVER (ORDER BY received_at) AS previous_power_w
            FROM measured
          ), summary AS (
            SELECT
              COALESCE(SUM(
                CASE WHEN previous_at IS NOT NULL AND power_w IS NOT NULL
                  AND previous_power_w IS NOT NULL
                  AND EXTRACT(EPOCH FROM (received_at - previous_at)) > 0
                  AND EXTRACT(EPOCH FROM (received_at - previous_at)) <= 120
                THEN (power_w + previous_power_w) / 2 *
                  EXTRACT(EPOCH FROM (received_at - previous_at)) / 3600000.0
                ELSE 0 END
              ), 0) AS energy_kwh,
              COALESCE(SUM(
                CASE WHEN previous_at IS NOT NULL AND power_w IS NOT NULL
                  AND previous_power_w IS NOT NULL
                  AND EXTRACT(EPOCH FROM (received_at - previous_at)) > 0
                  AND EXTRACT(EPOCH FROM (received_at - previous_at)) <= 120
                THEN EXTRACT(EPOCH FROM (received_at - previous_at))
                ELSE 0 END
              ), 0) AS covered_seconds,
              COUNT(*) FILTER (
                WHERE previous_at IS NOT NULL AND power_w IS NOT NULL
                  AND previous_power_w IS NOT NULL
                  AND EXTRACT(EPOCH FROM (received_at - previous_at)) > 0
                  AND EXTRACT(EPOCH FROM (received_at - previous_at)) <= 120
              ) AS integrated_intervals
            FROM intervals
          ), latest AS (
            SELECT received_at, power_w
            FROM measured ORDER BY received_at DESC LIMIT 1
          )
          SELECT latest.received_at, latest.power_w, summary.energy_kwh,
            summary.covered_seconds, summary.integrated_intervals
          FROM latest CROSS JOIN summary
        """, (target_id, source_identity)).fetchone()

        if row is None:
            return {
                "observedAt": None,
                "estimatedEnergyKwh": None,
                "coveredSeconds": 0.0,
                "integratedIntervals": 0,
            }

        conn.execute("""
          INSERT INTO snmp_feed_energy_state
            (target_id, source_identity, last_received_at, last_power_w,
             energy_kwh, covered_seconds, integrated_intervals)
          VALUES (%s, %s, %s, %s, %s, %s, %s)
          ON CONFLICT (target_id, source_identity) DO NOTHING
        """, (
            target_id, source_identity, row[0], row[1], float(row[2]),
            float(row[3]), int(row[4]),
        ))
        state = conn.execute(select_state, (target_id, source_identity)).fetchone()
        if state is None:
            raise RuntimeError("SNMP energy state backfill failed")
        return {
            "observedAt": state[0].isoformat(),
            "estimatedEnergyKwh": float(state[1]),
            "coveredSeconds": float(state[2]),
            "integratedIntervals": int(state[3]),
        }


def query_history(serial, window, raw_point_ids):
    if window not in WINDOWS:
        raise ValueError("unsupported window")

    if canonical_reads_primary() and raw_point_ids:
        mapping = _resolve_energy_identities(serial, raw_point_ids)
        requested = set(raw_point_ids)
        if set(mapping) != requested:
            raise HistoryQueryError("AMBIGUOUS_IDENTITY")
        identities = [mapping[raw_point_id] for raw_point_id in raw_point_ids]
        start, end = parse_range({"window": [window]})
        return query_history_legacy_aggregate(
            DSN,
            identities,
            start,
            end,
            "AUTO",
            1000,
        )

    interval, bucket = WINDOWS[window]
    params = [bucket, serial, interval]
    raw_filter = ""

    if raw_point_ids:
        raw_filter = " AND raw_point_id = ANY(%s)"
        params.append(raw_point_ids)

    sql = f"""
    WITH per_point AS (
      SELECT
        time_bucket(%s::interval, observed_at) AS bucket,
        raw_point_id,
        AVG(voltage_v) AS voltage_v,
        AVG(current_a) AS current_a,
        AVG(power_w) AS power_w,
        AVG(energy_kwh) AS energy_kwh
      FROM telemetry_samples
      WHERE source_identity = %s
        AND observed_at >= NOW() - %s::interval
        {raw_filter}
      GROUP BY bucket, raw_point_id
    )
    SELECT
      bucket,
      AVG(voltage_v) AS voltage_v,
      AVG(current_a) AS current_a,
      AVG(power_w) AS power_w,
      AVG(energy_kwh) AS energy_kwh,
      COUNT(*) AS active_breakers
    FROM per_point
    GROUP BY bucket
    ORDER BY bucket ASC
    """

    with psycopg.connect(DSN, autocommit=True) as conn:
        with conn.cursor() as cur:
            cur.execute(sql, params)
            rows = cur.fetchall()

    return [
        {
            "observedAt": row[0].isoformat(),
            "voltageV": None if row[1] is None else float(row[1]),
            "currentA": None if row[2] is None else float(row[2]),
            "powerW": None if row[3] is None else float(row[3]),
            "energyKwh": None if row[4] is None else float(row[4]),
            "activeBreakers": int(row[5]),
        }
        for row in rows
    ]


class Handler(BaseHTTPRequestHandler):
    def send_json(self, status, payload):
        data = json.dumps(payload, separators=(",", ":")).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(data)

    def authorized(self):
        if not ACCESS_TOKEN:
            return True
        supplied = self.headers.get("Authorization", "")
        expected = "Bearer " + ACCESS_TOKEN
        return hmac.compare_digest(supplied, expected)

    def do_GET(self):
        parsed = urlparse(self.path)

        if parsed.path == "/health":
            try:
                with psycopg.connect(DSN, autocommit=True) as conn:
                    with conn.cursor() as cur:
                        cur.execute("SELECT 1")
                        cur.fetchone()
                self.send_json(HTTPStatus.OK, {"status": "ok"})
            except Exception:
                self.send_json(HTTPStatus.SERVICE_UNAVAILABLE, {"status": "unavailable"})
            return

        if parsed.path in ("/history", "/entity-history", "/entity-latest", "/snmp-feed-series", "/snmp-feed-energy-total", "/industrial-history", "/canonical-history") and not self.authorized():
            self.send_json(HTTPStatus.UNAUTHORIZED, {"error": "unauthorized"})
            return

        if parsed.path == "/canonical-history":
            query = parse_qs(parsed.query)
            identity = text_value(query.get("energyIdentityId", [None])[0])
            requested = text_value(query.get("resolution", ["AUTO"])[0]) or "AUTO"
            try:
                point_budget = int(query.get("pointBudget", ["1000"])[0])
                start, end = parse_range(query)
                if not identity:
                    raise ValueError("energyIdentityId is required")
                self.send_json(
                    HTTPStatus.OK,
                    query_canonical_history(
                        DSN, identity, start, end, requested, point_budget
                    ),
                )
            except HistoryQueryError as error:
                status = (
                    HTTPStatus.NOT_FOUND
                    if error.code == "NO_DATA"
                    else HTTPStatus.CONFLICT
                )
                self.send_json(status, {"error": error.code})
            except (TypeError, ValueError):
                self.send_json(HTTPStatus.BAD_REQUEST, {"error": "invalid canonical history query"})
            except Exception:
                self.send_json(
                    HTTPStatus.SERVICE_UNAVAILABLE,
                    {"error": "HISTORY_STORE_UNAVAILABLE"},
                )
            return

        if parsed.path == "/industrial-history":
            try:
                self.send_json(HTTPStatus.OK, query_industrial(DSN, parse_qs(parsed.query)))
            except ValueError:
                self.send_json(HTTPStatus.BAD_REQUEST, {"error": "invalid industrial query"})
            except Exception:
                self.send_json(HTTPStatus.SERVICE_UNAVAILABLE, {"error": "industrial history unavailable"})
            return

        if parsed.path == "/entity-latest":
            query = parse_qs(parsed.query)
            ids = [text_value(value) for value in query.get("targetId", [])]
            target_type = query.get("targetType", [None])[0]
            if (not ids or len(ids) > 64 or not all(ids) or
                    len(set(ids)) != len(ids) or
                    target_type not in ("DEVICE", "EQUIPMENT", "ACCESS_PORT")):
                self.send_json(HTTPStatus.BAD_REQUEST, {"error": "invalid latest query"})
                return
            try:
                self.send_json(HTTPStatus.OK, {"samples": query_latest_entity_samples(ids, target_type)})
            except Exception:
                self.send_json(HTTPStatus.SERVICE_UNAVAILABLE, {"error": "entity latest query failed"})
            return


        if parsed.path == "/snmp-feed-energy-total":
            query = parse_qs(parsed.query)
            target_id = text_value(query.get("targetId", [None])[0])
            source = text_value(query.get("sourceIdentity", [None])[0])
            if not target_id or len(target_id) > 128 or not source or len(source) > 120:
                self.send_json(HTTPStatus.BAD_REQUEST, {"error": "invalid SNMP energy query"})
                return
            try:
                self.send_json(
                    HTTPStatus.OK,
                    query_snmp_feed_total_energy(target_id, source),
                )
            except Exception:
                self.send_json(
                    HTTPStatus.SERVICE_UNAVAILABLE,
                    {"error": "SNMP energy total unavailable"},
                )
            return

        if parsed.path == "/snmp-feed-series":
            query = parse_qs(parsed.query)
            target_id = text_value(query.get("targetId", [None])[0])
            source = text_value(query.get("sourceIdentity", [None])[0])
            window = query.get("window", [None])[0]
            if not target_id or len(target_id) > 128 or not source or len(source) > 120 or window not in WINDOWS:
                self.send_json(HTTPStatus.BAD_REQUEST, {"error": "invalid SNMP series query"})
                return
            try:
                self.send_json(HTTPStatus.OK, {"points": query_snmp_feed_series(target_id, source, window)})
            except Exception:
                self.send_json(HTTPStatus.SERVICE_UNAVAILABLE, {"error": "SNMP series unavailable"})
            return

        if parsed.path == "/entity-history":
            query = parse_qs(parsed.query)
            target_id = text_value(query.get("targetId", [None])[0])
            target_type = query.get("targetType", [None])[0]
            window = query.get("window", ["24h"])[0]
            if not target_id or target_type not in ("DEVICE", "EQUIPMENT", "ACCESS_PORT") or window not in WINDOWS:
                self.send_json(HTTPStatus.BAD_REQUEST, {"error": "invalid entity query"})
                return
            try:
                self.send_json(HTTPStatus.OK, {"samples": query_entity_history(target_id, target_type, window)})
            except HistoryQueryError as error:
                status = HTTPStatus.NOT_FOUND if error.code == "NO_DATA" else HTTPStatus.CONFLICT
                self.send_json(status, {"error": error.code})
            except Exception:
                self.send_json(HTTPStatus.SERVICE_UNAVAILABLE, {"error": "entity history query failed"})
            return

        if parsed.path != "/history":
            self.send_json(HTTPStatus.NOT_FOUND, {"error": "not found"})
            return

        query = parse_qs(parsed.query)
        serial = text_value(query.get("serial", [None])[0])
        window = text_value(query.get("window", ["24h"])[0]) or "24h"
        raw_point_ids = [value for value in query.get("rawPointId", []) if text_value(value)]

        if not serial:
            self.send_json(HTTPStatus.BAD_REQUEST, {"error": "serial is required"})
            return
        if window not in WINDOWS:
            self.send_json(HTTPStatus.BAD_REQUEST, {"error": "unsupported window"})
            return
        if len(raw_point_ids) > 256:
            self.send_json(HTTPStatus.BAD_REQUEST, {"error": "too many rawPointId filters"})
            return

        try:
            points = query_history(serial, window, raw_point_ids)
            self.send_json(
                HTTPStatus.OK,
                {"serial": serial, "window": window, "points": points},
            )
        except HistoryQueryError as error:
            status = HTTPStatus.NOT_FOUND if error.code == "NO_DATA" else HTTPStatus.CONFLICT
            self.send_json(status, {"error": error.code})
        except Exception:
            self.send_json(HTTPStatus.INTERNAL_SERVER_ERROR, {"error": "history query failed"})

    def do_POST(self):
        if urlparse(self.path).path not in (
            "/samples", "/snmp-batch", "/industrial-batch", "/canonical-sample",
            "/rollups/materialize", "/rollups/lifecycle",
            "/migration/start", "/migration/seed", "/migration/backfill",
            "/migration/mode", "/migration/freeze", "/migration/complete",
            "/lifecycle/freeze", "/lifecycle/archive",
            "/lifecycle/ready", "/lifecycle/audit",
            "/acceptance/start", "/acceptance/gate",
            "/acceptance/artifact", "/acceptance/finalize",
            "/acceptance/authorize", "/acceptance/revoke-authorization"
        ):
            self.send_json(HTTPStatus.NOT_FOUND, {"error": "not found"})
            return
        if not self.authorized():
            self.send_json(HTTPStatus.UNAUTHORIZED, {"error": "unauthorized"})
            return

        try:
            length = int(self.headers.get("Content-Length", "0"))
        except ValueError:
            length = 0

        if length < 1 or length > MAX_BODY:
            self.send_json(HTTPStatus.REQUEST_ENTITY_TOO_LARGE, {"error": "invalid body size"})
            return

        try:
            payload = json.loads(self.rfile.read(length))
            if urlparse(self.path).path == "/acceptance/start":
                body = record(payload)
                if body is None:
                    raise ValueError("invalid acceptance start")
                required_text = (
                    "releaseSha", "environmentId", "storageDomain",
                    "schemaVersion", "capacityProfileId",
                    "modbusContractVersion", "modbusContractSha256",
                    "operatorIdentity"
                )
                values = {key: text_value(body.get(key)) for key in required_text}
                if any(not values[key] for key in required_text):
                    raise ValueError("acceptance identity fields required")
                self.send_json(
                    HTTPStatus.CREATED,
                    acceptance_start_run(
                        DSN,
                        values["releaseSha"],
                        values["environmentId"],
                        values["storageDomain"],
                        values["schemaVersion"],
                        values["capacityProfileId"],
                        values["modbusContractVersion"],
                        values["modbusContractSha256"],
                        record(body.get("configHashes")) or {},
                        record(body.get("applicabilityContext")) or {},
                        values["operatorIdentity"],
                    ),
                )
                return
            if urlparse(self.path).path == "/acceptance/gate":
                body = record(payload)
                if body is None:
                    raise ValueError("invalid acceptance gate")
                run_id = text_value(body.get("acceptanceRunId"))
                gate_id = text_value(body.get("gateId"))
                result_value = text_value(body.get("result"))
                owner = text_value(body.get("owner"))
                if not run_id or not gate_id or not result_value or not owner:
                    raise ValueError("acceptance gate fields required")
                self.send_json(
                    HTTPStatus.OK,
                    acceptance_record_gate(
                        DSN,
                        run_id,
                        gate_id,
                        result_value,
                        record(body.get("evidence")) or {},
                        owner,
                        tolerance=record(body.get("tolerance")) or {},
                        applicability=record(body.get("applicability")) or {},
                    ),
                )
                return
            if urlparse(self.path).path == "/acceptance/artifact":
                body = record(payload)
                if body is None:
                    raise ValueError("invalid acceptance artifact")
                run_id = text_value(body.get("acceptanceRunId"))
                artifact_type = text_value(body.get("artifactType"))
                artifact_ref = text_value(body.get("artifactRef"))
                digest = text_value(body.get("sha256"))
                if not run_id or not artifact_type or not artifact_ref:
                    raise ValueError("acceptance artifact fields required")
                acceptance_add_artifact(
                    DSN,
                    run_id,
                    artifact_type,
                    artifact_ref,
                    sha256=digest,
                    metadata=record(body.get("metadata")) or {},
                )
                self.send_json(HTTPStatus.OK, {"accepted": True})
                return
            if urlparse(self.path).path == "/acceptance/finalize":
                body = record(payload)
                if body is None:
                    raise ValueError("invalid acceptance finalize")
                run_id = text_value(body.get("acceptanceRunId"))
                if not run_id:
                    raise ValueError("acceptanceRunId required")
                self.send_json(
                    HTTPStatus.OK,
                    acceptance_finalize_run(DSN, run_id),
                )
                return
            if urlparse(self.path).path == "/acceptance/authorize":
                body = record(payload)
                if body is None:
                    raise ValueError("invalid acceptance authorization")
                run_id = text_value(body.get("acceptanceRunId"))
                authorized_by = text_value(body.get("authorizedBy"))
                authorization_ref = text_value(body.get("authorizationRef"))
                datasets = body.get("datasetAllowlist")
                if (
                    not run_id or not authorized_by or not authorization_ref
                    or not isinstance(datasets, list)
                    or not all(isinstance(item, str) and item.strip() for item in datasets)
                ):
                    raise ValueError("invalid Guardian authorization fields")
                self.send_json(
                    HTTPStatus.CREATED,
                    acceptance_authorize_guardian(
                        DSN,
                        run_id,
                        [item.strip() for item in datasets],
                        authorized_by,
                        authorization_ref,
                    ),
                )
                return
            if urlparse(self.path).path == "/acceptance/revoke-authorization":
                body = record(payload)
                if body is None:
                    raise ValueError("invalid authorization revocation")
                authorization_id = text_value(body.get("authorizationId"))
                actor = text_value(body.get("actor"))
                reason = text_value(body.get("reason"))
                if not authorization_id or not actor or not reason:
                    raise ValueError("authorization revocation fields required")
                self.send_json(
                    HTTPStatus.OK,
                    acceptance_revoke_authorization(
                        DSN, authorization_id, actor, reason
                    ),
                )
                return
            if urlparse(self.path).path == "/lifecycle/freeze":
                body = record(payload)
                if body is None:
                    raise ValueError("invalid lifecycle freeze")
                dataset = text_value(body.get("dataset"))
                start = timestamp(body.get("from"))
                end = timestamp(body.get("to"))
                actor = text_value(body.get("actor"))
                reason = text_value(body.get("reason")) or "P8 freeze barrier"
                if not dataset or start is None or end is None:
                    raise ValueError("invalid lifecycle freeze fields")
                self.send_json(
                    HTTPStatus.OK,
                    freeze_lifecycle_range(
                        DSN, dataset, start, end, actor=actor, reason=reason
                    ),
                )
                return
            if urlparse(self.path).path == "/lifecycle/archive":
                body = record(payload)
                if body is None:
                    raise ValueError("invalid lifecycle archive")
                lifecycle_id = text_value(body.get("lifecycleRangeId"))
                archive_id = text_value(body.get("archiveId"))
                actor = text_value(body.get("actor"))
                if not lifecycle_id:
                    raise ValueError("lifecycleRangeId required")
                self.send_json(
                    HTTPStatus.OK,
                    lifecycle_archive_committed(
                        DSN,
                        lifecycle_id,
                        archive_id=archive_id,
                        actor=actor,
                    ),
                )
                return
            if urlparse(self.path).path == "/lifecycle/ready":
                body = record(payload)
                if body is None:
                    raise ValueError("invalid lifecycle ready")
                lifecycle_id = text_value(body.get("lifecycleRangeId"))
                storage_domain = (
                    text_value(body.get("storageDomain")) or "timescale-primary"
                )
                actor = text_value(body.get("actor"))
                if not lifecycle_id:
                    raise ValueError("lifecycleRangeId required")
                self.send_json(
                    HTTPStatus.OK,
                    mark_retirement_ready(
                        DSN,
                        lifecycle_id,
                        storage_domain=storage_domain,
                        actor=actor,
                    ),
                )
                return
            if urlparse(self.path).path == "/lifecycle/audit":
                body = record(payload) or {}
                storage_domain = (
                    text_value(body.get("storageDomain")) or "timescale-primary"
                )
                self.send_json(
                    HTTPStatus.OK,
                    audit_lifecycle_safety(DSN, storage_domain),
                )
                return
            if urlparse(self.path).path == "/migration/start":
                body = record(payload)
                if body is None:
                    raise ValueError("invalid migration start")
                release_id = text_value(body.get("releaseId"))
                operator = text_value(body.get("operatorIdentity"))
                t0 = timestamp(body.get("t0")) if body.get("t0") is not None else None
                if not release_id:
                    raise ValueError("releaseId required")
                self.send_json(
                    HTTPStatus.CREATED,
                    start_run(
                        DSN,
                        release_id,
                        operator_identity=operator,
                        t0=t0,
                        source_capture_inventory=record(body.get("sourceCaptureInventory")),
                    ),
                )
                return
            if urlparse(self.path).path == "/migration/seed":
                body = record(payload)
                if body is None:
                    raise ValueError("invalid migration seed")
                run_id = text_value(body.get("migrationRunId"))
                action = text_value(body.get("action"))
                if not run_id:
                    raise ValueError("migrationRunId required")
                if action == "energy-baseline":
                    result = seed_energy_baselines(DSN, run_id)
                elif action == "legacy-intervals":
                    historical_max_gap = body.get("historicalMaxGapSeconds")
                    if (
                        isinstance(historical_max_gap, bool)
                        or not isinstance(historical_max_gap, int)
                    ):
                        raise ValueError(
                            "historicalMaxGapSeconds is required for legacy interval reconstruction"
                        )
                    result = reconstruct_legacy_intervals(
                        DSN,
                        run_id,
                        historical_max_gap,
                    )
                elif action == "current":
                    result = seed_current_state(DSN, run_id)
                else:
                    raise ValueError("invalid migration seed action")
                self.send_json(HTTPStatus.OK, result)
                return
            if urlparse(self.path).path == "/migration/backfill":
                body = record(payload)
                if body is None:
                    raise ValueError("invalid migration backfill")
                run_id = text_value(body.get("migrationRunId"))
                phase = text_value(body.get("phase"))
                start = timestamp(body.get("from"))
                end = timestamp(body.get("to"))
                if not run_id or start is None or end is None:
                    raise ValueError("invalid migration backfill range")
                if phase == "hourly":
                    result = backfill_hourly(
                        DSN,
                        run_id,
                        start,
                        end,
                        int(body.get("chunkHours", 24)),
                    )
                elif phase == "coarse":
                    result = compose_permanent_tiers(DSN, run_id, start, end)
                else:
                    raise ValueError("invalid migration backfill phase")
                self.send_json(HTTPStatus.OK, result)
                return
            if urlparse(self.path).path == "/migration/freeze":
                body = record(payload)
                if body is None:
                    raise ValueError("invalid migration freeze")
                run_id = text_value(body.get("migrationRunId"))
                start = timestamp(body.get("from"))
                end = timestamp(body.get("to"))
                if not run_id or start is None or end is None:
                    raise ValueError("invalid migration freeze range")
                self.send_json(
                    HTTPStatus.OK,
                    freeze_verified_hourly(DSN, run_id, start, end),
                )
                return
            if urlparse(self.path).path == "/migration/mode":
                body = record(payload)
                if body is None:
                    raise ValueError("invalid migration mode")
                run_id = text_value(body.get("migrationRunId"))
                target = text_value(body.get("targetMode"))
                if not run_id or not target:
                    raise ValueError("migration mode fields required")
                self.send_json(HTTPStatus.OK, transition_mode(DSN, run_id, target))
                return
            if urlparse(self.path).path == "/migration/complete":
                body = record(payload)
                if body is None:
                    raise ValueError("invalid migration completion")
                run_id = text_value(body.get("migrationRunId"))
                if not run_id:
                    raise ValueError("migrationRunId required")
                self.send_json(HTTPStatus.OK, complete_run(DSN, run_id))
                return
            if urlparse(self.path).path == "/rollups/materialize":
                body = record(payload)
                if body is None:
                    raise ValueError("invalid rollup request")
                resolution = text_value(body.get("resolution"))
                start = timestamp(body.get("from"))
                end = timestamp(body.get("to"))
                lifecycle = text_value(body.get("lifecycle")) or "OPEN"
                if (
                    resolution not in ("HOURLY", "DAILY", "MONTHLY")
                    or start is None or end is None
                    or lifecycle not in ("OPEN", "FINALIZED")
                ):
                    raise ValueError("invalid rollup materialization request")
                result = (
                    materialize_hourly(DSN, start, end, lifecycle)
                    if resolution == "HOURLY"
                    else materialize_coarse(DSN, resolution, start, end, lifecycle)
                )
                self.send_json(HTTPStatus.OK, result)
                return
            if urlparse(self.path).path == "/rollups/lifecycle":
                body = record(payload)
                if body is None:
                    raise ValueError("invalid lifecycle request")
                resolution = text_value(body.get("resolution"))
                start = timestamp(body.get("from"))
                end = timestamp(body.get("to"))
                target = text_value(body.get("target"))
                if (
                    resolution not in ("HOURLY", "DAILY", "MONTHLY")
                    or start is None or end is None
                    or target not in ("FINALIZED", "VERIFIED", "FROZEN")
                ):
                    raise ValueError("invalid rollup lifecycle request")
                self.send_json(
                    HTTPStatus.OK,
                    advance_lifecycle(DSN, resolution, start, end, target),
                )
                return
            if urlparse(self.path).path == "/canonical-sample":
                self.send_json(HTTPStatus.ACCEPTED, project_canonical_sample(DSN, payload))
                return
            if urlparse(self.path).path == "/industrial-batch":
                self.send_json(HTTPStatus.ACCEPTED, {"accepted": insert_industrial(DSN, payload)})
                return
            if urlparse(self.path).path == "/snmp-batch":
                result = insert_snmp_batch(payload)
                self.send_json(HTTPStatus.ACCEPTED, result)
                return
            inserted = 0
            if isinstance(payload, dict) and "entitySample" in payload:
                inserted += insert_entity_sample(payload["entitySample"])
            if isinstance(payload, dict) and "readings" in payload:
                inserted += insert_samples(payload)
            elif not isinstance(payload, dict) or "entitySample" not in payload:
                raise ValueError("invalid sample envelope")
            self.send_json(HTTPStatus.ACCEPTED, {"accepted": inserted})
        except (
            SnmpBatchConflict,
            SnmpBatchOutOfOrder,
            CanonicalConflict,
            MigrationConflict,
            LifecycleConflict,
            AcceptanceConflict,
        ) as error:
            self.send_json(HTTPStatus.CONFLICT, {"error": str(error)})
        except ValueError as error:
            self.send_json(HTTPStatus.BAD_REQUEST, {"error": str(error)})
        except Exception:
            self.send_json(HTTPStatus.INTERNAL_SERVER_ERROR, {"error": "sample write failed"})

    def log_message(self, format, *args):
        return


if __name__ == "__main__":
    with psycopg.connect(DSN) as conn:
        conn.execute(Path(__file__).with_name("002-entity-telemetry.sql").read_text())
        conn.execute(Path(__file__).with_name("003-snmp-atomic-batches.sql").read_text())
        conn.execute(Path(__file__).with_name("004-industrial-observations.sql").read_text())
        conn.execute(Path(__file__).with_name("005-snmp-feed-energy.sql").read_text())
        conn.execute(Path(__file__).with_name("006-current-calibration.sql").read_text())
        conn.execute(Path(__file__).with_name("007-canonical-current-energy.sql").read_text())
        conn.execute(Path(__file__).with_name("008-historical-rollups.sql").read_text())
        conn.execute(Path(__file__).with_name("009-history-router.sql").read_text())
        conn.execute(Path(__file__).with_name("010-migration-ledger.sql").read_text())
        conn.execute(Path(__file__).with_name("011-storage-guardian.sql").read_text())
        conn.execute(Path(__file__).with_name("012-cold-archive.sql").read_text())
        conn.execute(Path(__file__).with_name("013-timescale-lifecycle.sql").read_text())
        conn.execute(Path(__file__).with_name("014-capacity-measurements.sql").read_text())
        conn.execute(Path(__file__).with_name("015-acceptance-gates.sql").read_text())
        conn.execute(Path(__file__).with_name("016-guardian-controls.sql").read_text())
    server = ThreadingHTTPServer((HOST, PORT), Handler)
    print(f"SITE_MAPPER_TELEMETRY_STORE_READY host={HOST} port={PORT}", flush=True)
    server.serve_forever()
