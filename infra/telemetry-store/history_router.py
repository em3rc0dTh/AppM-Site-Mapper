import calendar
import math
from datetime import datetime, timedelta, timezone

import psycopg


UTC = timezone.utc
DEFAULT_POINT_BUDGET = 1000
MAX_POINT_BUDGET = 5000
WINDOWS = {
    "24h": timedelta(hours=24),
    "7d": timedelta(days=7),
    "15d": timedelta(days=15),
    "1M": timedelta(days=30),
    "1Y": timedelta(days=365),
}


class HistoryQueryError(Exception):
    def __init__(self, code, message=None):
        super().__init__(message or code)
        self.code = code


def _utc(value):
    if not isinstance(value, datetime) or value.tzinfo is None:
        raise ValueError("timezone-aware timestamp required")
    return value.astimezone(UTC)


def record_watermark(conn, at, dataset="telemetry_samples", resolution="RAW"):
    at = _utc(at)
    conn.execute(
        """
        INSERT INTO telemetry_dataset_watermark (
          dataset, resolution, available_from, available_to, updated_at
        ) VALUES (%s,%s,%s,%s,NOW())
        ON CONFLICT (dataset, resolution)
        DO UPDATE SET
          available_from = CASE
            WHEN telemetry_dataset_watermark.available_from IS NULL
              THEN EXCLUDED.available_from
            ELSE LEAST(telemetry_dataset_watermark.available_from, EXCLUDED.available_from)
          END,
          available_to = CASE
            WHEN telemetry_dataset_watermark.available_to IS NULL
              THEN EXCLUDED.available_to
            ELSE GREATEST(telemetry_dataset_watermark.available_to, EXCLUDED.available_to)
          END,
          updated_at = NOW()
        """,
        (dataset, resolution, at, at),
    )


def raw_watermark(conn):
    row = conn.execute(
        """
        SELECT available_from, available_to
        FROM telemetry_dataset_watermark
        WHERE dataset = 'telemetry_samples' AND resolution = 'RAW'
        """
    ).fetchone()
    return (row[0], row[1]) if row else (None, None)


def _floor(value, resolution):
    value = _utc(value)
    if resolution == "RAW":
        minute = value.minute - (value.minute % 5)
        return value.replace(minute=minute, second=0, microsecond=0)
    if resolution == "HOURLY":
        return value.replace(minute=0, second=0, microsecond=0)
    if resolution == "DAILY":
        return value.replace(hour=0, minute=0, second=0, microsecond=0)
    if resolution == "MONTHLY":
        return value.replace(day=1, hour=0, minute=0, second=0, microsecond=0)
    raise ValueError("invalid resolution")


def _next(value, resolution):
    if resolution == "RAW":
        return value + timedelta(minutes=5)
    if resolution == "HOURLY":
        return value + timedelta(hours=1)
    if resolution == "DAILY":
        return value + timedelta(days=1)
    if resolution == "MONTHLY":
        year = value.year + (1 if value.month == 12 else 0)
        month = 1 if value.month == 12 else value.month + 1
        return value.replace(year=year, month=month)
    raise ValueError("invalid resolution")


def _bucket_count(start, end, resolution, stop_at=MAX_POINT_BUDGET + 1):
    cursor = _floor(start, resolution)
    count = 0
    while cursor < end and count < stop_at:
        count += 1
        cursor = _next(cursor, resolution)
    return count


def _coverage_ranges(conn, resolution):
    rows = conn.execute(
        """
        SELECT range_start, range_end, lifecycle
        FROM telemetry_history_coverage
        WHERE dataset = 'telemetry' AND resolution = %s
          AND lifecycle IN ('FINALIZED','VERIFIED','FROZEN','RAW_DROPPED')
        ORDER BY range_start
        """,
        (resolution,),
    ).fetchall()
    return [(row[0], row[1], row[2]) for row in rows]


def _range_covered(ranges, start, end):
    if end <= start:
        return True
    cursor = start
    for left, right, _ in ranges:
        if right <= cursor:
            continue
        if left > cursor:
            return False
        cursor = max(cursor, right)
        if cursor >= end:
            return True
    return False


def _raw_overlaps(watermark, start, end):
    left, right = watermark
    return (
        left is not None
        and right is not None
        and right >= start
        and left < end
    )


def _raw_supports_start(watermark, start):
    left, right = watermark
    return left is not None and right is not None and left <= start <= right


def _select_resolution(conn, start, end, requested, budget):
    raw = raw_watermark(conn)
    if requested == "RAW":
        if not _raw_supports_start(raw, start):
            raise HistoryQueryError("RESOLUTION_UNAVAILABLE")
        return "RAW"

    if requested in ("HOURLY", "DAILY", "MONTHLY"):
        ranges = _coverage_ranges(conn, requested)
        aligned_start = _floor(start, requested)
        aligned_end = _next(_floor(end - timedelta(microseconds=1), requested), requested)
        if _range_covered(ranges, aligned_start, aligned_end):
            return requested
        if requested == "HOURLY" and _raw_overlaps(raw, aligned_start, aligned_end):
            return requested
        raise HistoryQueryError("HISTORY_NOT_READY")

    if requested != "AUTO":
        raise HistoryQueryError("RESOLUTION_UNAVAILABLE")

    if (
        _raw_supports_start(raw, start)
        and _bucket_count(start, end, "RAW", budget + 1) <= budget
    ):
        return "RAW"

    for resolution in ("HOURLY", "DAILY", "MONTHLY"):
        if _bucket_count(start, end, resolution, budget + 1) > budget:
            continue
        ranges = _coverage_ranges(conn, resolution)
        aligned_start = _floor(start, resolution)
        aligned_end = _next(_floor(end - timedelta(microseconds=1), resolution), resolution)
        if _range_covered(ranges, aligned_start, aligned_end):
            return resolution
        if resolution == "HOURLY" and _raw_overlaps(raw, aligned_start, aligned_end):
            return resolution

    raise HistoryQueryError("HISTORY_NOT_READY")


def _stats(
    first_value,
    first_at,
    last_value,
    last_at,
    minimum,
    maximum,
    average,
    stddev,
    count,
    sum_value,
    sum_squares,
    quality,
):
    return {
        "firstValue": None if first_value is None else float(first_value),
        "firstAt": first_at.isoformat() if first_at else None,
        "lastValue": None if last_value is None else float(last_value),
        "lastAt": last_at.isoformat() if last_at else None,
        "minValue": None if minimum is None else float(minimum),
        "maxValue": None if maximum is None else float(maximum),
        "avgValue": None if average is None else float(average),
        "stddev": None if stddev is None else float(stddev),
        "validCount": int(count or 0),
        "metricPresentCount": int(count or 0),
        "sumValue": float(sum_value or 0.0),
        "sumSquares": float(sum_squares or 0.0),
        "qualityCounts": {quality: int(count or 0)} if count else {},
    }


def _power_at(p0, p1, total_seconds, offset):
    if total_seconds <= 0:
        return p1
    return p0 + (p1 - p0) * offset / total_seconds


def _energy_between(p0, p1, total_seconds, a, b):
    if b <= a or total_seconds <= 0:
        return 0.0
    pa = _power_at(p0, p1, total_seconds, a)
    pb = _power_at(p0, p1, total_seconds, b)
    return (pa + pb) / 2 * (b - a) / 3_600_000.0


def _energy_raw_buckets(conn, identity, start, end, resolution):
    events = conn.execute(
        """
        SELECT integration_at, power_w, energy_delta_kwh, disposition,
          interval_start_at, interval_start_power_w,
          lifetime_before_kwh, lifetime_after_kwh
        FROM telemetry_energy_events
        WHERE energy_identity_id = %s
          AND integration_at > %s
          AND integration_at < %s
          AND disposition IN ('INTEGRATED','VALID_ZERO','GAP_REANCHOR')
        ORDER BY integration_at
        """,
        (identity, start - timedelta(days=1), end + timedelta(microseconds=1)),
    ).fetchall()

    result = {}
    for event in events:
        integration_at, p1, accepted_delta, disposition, t0, p0, life0, life1 = event
        if disposition == "GAP_REANCHOR":
            bucket = _floor(integration_at, resolution)
            if bucket < _floor(start, resolution) or bucket >= end:
                continue
            item = result.setdefault(
                bucket,
                {
                    "energyDeltaKwh": 0.0,
                    "coveredSeconds": 0.0,
                    "integratedIntervals": 0,
                    "intervalPieces": 0,
                    "gapIntervals": 0,
                    "lifetimeStartKwh": None,
                    "lifetimeEndKwh": None,
                },
            )
            item["gapIntervals"] += 1
            continue
        if (
            accepted_delta is None
            or t0 is None
            or p0 is None
            or p1 is None
            or integration_at <= t0
        ):
            continue

        total_seconds = (integration_at - t0).total_seconds()
        cursor = max(t0, start)
        accumulated_before_cursor = _energy_between(
            abs(float(p0)),
            abs(float(p1)),
            total_seconds,
            0.0,
            max(0.0, (cursor - t0).total_seconds()),
        )
        while cursor < min(integration_at, end):
            bucket = _floor(cursor, resolution)
            boundary = min(_next(bucket, resolution), integration_at, end)
            a = (cursor - t0).total_seconds()
            b = (boundary - t0).total_seconds()
            delta = _energy_between(abs(float(p0)), abs(float(p1)), total_seconds, a, b)
            item = result.setdefault(
                bucket,
                {
                    "energyDeltaKwh": 0.0,
                    "coveredSeconds": 0.0,
                    "integratedIntervals": 0,
                    "intervalPieces": 0,
                    "gapIntervals": 0,
                    "lifetimeStartKwh": None,
                    "lifetimeEndKwh": None,
                },
            )
            if item["lifetimeStartKwh"] is None and life0 is not None:
                item["lifetimeStartKwh"] = float(life0) + accumulated_before_cursor
            item["energyDeltaKwh"] += delta
            item["coveredSeconds"] += b - a
            item["intervalPieces"] += 1
            if boundary == integration_at:
                item["integratedIntervals"] += 1
            accumulated_before_cursor += delta
            if life0 is not None:
                item["lifetimeEndKwh"] = float(life0) + accumulated_before_cursor
            cursor = boundary

    for item in result.values():
        item["reconciliationAdjustmentKwh"] = 0.0
        item["quality"] = "PARTIAL" if item["gapIntervals"] else "GOOD"
    return result


def _query_raw(conn, identity, start, end, resolution):
    interval = "5 minutes" if resolution == "RAW" else "1 hour"
    rows = conn.execute(
        """
        SELECT time_bucket(%s::interval, observed_at) AS bucket,
          MIN(source_identity) AS source_identity,
          MIN(device_id) AS device_id,
          MIN(shelf_id) AS shelf_id,
          MIN(frame_id) AS frame_id,
          MIN(panel_id) AS panel_id,
          MIN(raw_point_id) AS raw_point_id,
          MIN(current_calibration_version) AS calibration_version,
          first(voltage_v, observed_at), first(observed_at, observed_at) FILTER (WHERE voltage_v IS NOT NULL),
          last(voltage_v, observed_at), last(observed_at, observed_at) FILTER (WHERE voltage_v IS NOT NULL),
          MIN(voltage_v), MAX(voltage_v), AVG(voltage_v), STDDEV_POP(voltage_v),
          COUNT(voltage_v), SUM(voltage_v), SUM(voltage_v * voltage_v),
          first(current_a, observed_at), first(observed_at, observed_at) FILTER (WHERE current_a IS NOT NULL),
          last(current_a, observed_at), last(observed_at, observed_at) FILTER (WHERE current_a IS NOT NULL),
          MIN(current_a), MAX(current_a), AVG(current_a), STDDEV_POP(current_a),
          COUNT(current_a), SUM(current_a), SUM(current_a * current_a),
          first(power_w, observed_at), first(observed_at, observed_at) FILTER (WHERE power_w IS NOT NULL),
          last(power_w, observed_at), last(observed_at, observed_at) FILTER (WHERE power_w IS NOT NULL),
          MIN(power_w), MAX(power_w), AVG(power_w), STDDEV_POP(power_w),
          COUNT(power_w), SUM(power_w), SUM(power_w * power_w),
          COUNT(*)
        FROM telemetry_samples
        WHERE breaker_id = %s
          AND observed_at >= %s AND observed_at < %s
        GROUP BY bucket
        ORDER BY bucket
        """,
        (interval, identity, start, end),
    ).fetchall()

    energy = _energy_raw_buckets(conn, identity, start, end, resolution)
    points = []
    for row in rows:
        bucket = row[0]
        points.append(
            {
                "bucketStart": bucket.isoformat(),
                "bucketEnd": _next(bucket, resolution).isoformat(),
                "energyIdentityId": identity,
                "provenance": {
                    "sourceIdentity": row[1],
                    "deviceId": row[2],
                    "shelfId": row[3],
                    "frameId": row[4],
                    "panelId": row[5],
                    "rawPointId": row[6],
                    "calibrationVersion": row[7],
                    "authorityVersion": "SITE_MAPPER_VI_V1",
                },
                "voltage": _stats(*row[8:19], "GOOD"),
                "current": _stats(*row[19:30], "GOOD"),
                "power": _stats(*row[30:41], "ESTIMATED"),
                "energy": energy.get(
                    bucket,
                    {
                        "energyDeltaKwh": 0.0,
                        "coveredSeconds": 0.0,
                        "integratedIntervals": 0,
                        "intervalPieces": 0,
                        "gapIntervals": 0,
                        "lifetimeStartKwh": None,
                        "lifetimeEndKwh": None,
                        "reconciliationAdjustmentKwh": 0.0,
                        "quality": "PARTIAL",
                    },
                ),
                "observationCount": int(row[41]),
                "sourceTier": "RAW",
                "lifecycle": "OPEN",
            }
        )
    return points


def _rollup_table(resolution):
    return {
        "HOURLY": "telemetry_rollup_hourly",
        "DAILY": "telemetry_rollup_daily",
        "MONTHLY": "telemetry_rollup_monthly",
    }[resolution]


def _query_rollup(conn, identity, start, end, resolution):
    table = _rollup_table(resolution)
    rows = conn.execute(
        f"""
        SELECT bucket_start, bucket_end, energy_identity_id, source_identity,
          device_id, shelf_id, frame_id, panel_id, raw_point_id,
          calibration_version, authority_version, epoch_id,
          voltage_stats, current_stats, power_stats, energy_stats,
          observation_count, lifecycle, provenance_key
        FROM {table}
        WHERE energy_identity_id = %s
          AND bucket_start < %s AND bucket_end > %s
          AND lifecycle IN ('FINALIZED','VERIFIED','FROZEN')
        ORDER BY bucket_start, provenance_key
        """,
        (identity, end, start),
    ).fetchall()
    return [
        {
            "bucketStart": row[0].isoformat(),
            "bucketEnd": row[1].isoformat(),
            "energyIdentityId": row[2],
            "provenance": {
                "sourceIdentity": row[3],
                "deviceId": row[4],
                "shelfId": row[5],
                "frameId": row[6],
                "panelId": row[7],
                "rawPointId": row[8],
                "calibrationVersion": row[9],
                "authorityVersion": row[10],
                "epochId": row[11],
                "provenanceKey": row[18],
            },
            "voltage": row[12],
            "current": row[13],
            "power": row[14],
            "energy": row[15],
            "observationCount": int(row[16]),
            "sourceTier": resolution,
            "lifecycle": row[17],
        }
        for row in rows
    ]


def _merge_hourly_with_raw(conn, identity, start, end):
    permanent = _query_rollup(conn, identity, start, end, "HOURLY")
    occupied = {
        (point["bucketStart"], point["provenance"]["sourceIdentity"])
        for point in permanent
    }
    raw = _query_raw(conn, identity, start, end, "HOURLY")
    fallback = [
        point
        for point in raw
        if (point["bucketStart"], point["provenance"]["sourceIdentity"]) not in occupied
    ]
    return sorted(permanent + fallback, key=lambda p: (p["bucketStart"], str(p["provenance"])))


def _query_history_conn(
    conn,
    identity,
    start,
    end,
    requested="AUTO",
    point_budget=DEFAULT_POINT_BUDGET,
):
    if not isinstance(identity, str) or not identity.strip() or len(identity) > 160:
        raise ValueError("invalid energy identity")
    start = _utc(start)
    end = _utc(end)
    if end <= start:
        raise ValueError("invalid historical range")
    if (end - start) > timedelta(days=3650):
        raise ValueError("historical range too large")
    if not isinstance(point_budget, int) or not (1 <= point_budget <= MAX_POINT_BUDGET):
        raise ValueError("invalid point budget")

    requested = requested.upper()
    raw = raw_watermark(conn)
    effective = _select_resolution(conn, start, end, requested, point_budget)
    if effective == "RAW":
        points = _query_raw(conn, identity, start, end, "RAW")
        tiers = ["RAW"] if points else []
        effective_resolution = "5m"
    elif effective == "HOURLY":
        points = _merge_hourly_with_raw(conn, identity, start, end)
        tiers = sorted({point["sourceTier"] for point in points})
        effective_resolution = "1h"
    else:
        points = _query_rollup(conn, identity, start, end, effective)
        tiers = [effective] if points else []
        effective_resolution = "1d" if effective == "DAILY" else "1mo"

    if not points:
        raise HistoryQueryError("NO_DATA")

    if len(points) > point_budget:
        raise HistoryQueryError("RESOLUTION_UNAVAILABLE")

    first_bucket = datetime.fromisoformat(points[0]["bucketStart"])
    last_bucket_end = max(datetime.fromisoformat(p["bucketEnd"]) for p in points)
    exact_start = first_bucket == start
    exact_end = last_bucket_end == end
    partial_boundaries = []
    if first_bucket < start:
        partial_boundaries.append(points[0]["bucketStart"])
    if last_bucket_end > end:
        partial_boundaries.append(points[-1]["bucketStart"])

    gap_count = sum(
        int((point.get("energy") or {}).get("gapIntervals", 0))
        for point in points
    )
    degraded = (
        requested not in ("AUTO", effective)
        and not (requested == "RAW" and effective == "RAW")
    )

    return {
        "schemaVersion": 1,
        "energyIdentityId": identity,
        "requestedFrom": start.isoformat(),
        "requestedTo": end.isoformat(),
        "effectiveFrom": first_bucket.isoformat(),
        "effectiveTo": last_bucket_end.isoformat(),
        "requestedResolution": requested,
        "effectiveResolution": effective_resolution,
        "tiersUsed": tiers,
        "rawAvailable": _raw_overlaps(raw, start, end),
        "exactRange": exact_start and exact_end,
        "degradedResolution": degraded,
        "gapCount": gap_count,
        "partialBoundaryBuckets": partial_boundaries,
        "coverage": "PARTIAL" if gap_count or partial_boundaries else "COMPLETE",
        "points": points,
    }


def query_history(dsn, identity, start, end, requested="AUTO", point_budget=DEFAULT_POINT_BUDGET):
    with psycopg.connect(dsn) as conn:
        return _query_history_conn(
            conn,
            identity,
            start,
            end,
            requested,
            point_budget,
        )


def query_history_legacy_aggregate(
    dsn,
    identities,
    start,
    end,
    requested="AUTO",
    point_budget=DEFAULT_POINT_BUDGET,
):
    """P4-backed compatibility projection for the existing BDFB/PANEL chart API.

    V/I/P preserve the legacy chart's AVG presentation, but use mergeable
    sum/count statistics rather than AVG(AVG). Energy is interval consumption:
    the sum of canonical energyDeltaKwh across unique breaker identities.
    """
    identities = list(dict.fromkeys(identities))
    if not identities or len(identities) > 256:
        raise ValueError("invalid energy identities")
    if any(
        not isinstance(identity, str)
        or not identity.strip()
        or len(identity) > 160
        for identity in identities
    ):
        raise ValueError("invalid energy identity")

    start = _utc(start)
    end = _utc(end)
    requested = requested.upper()
    aggregates = {}

    with psycopg.connect(dsn) as conn:
        # Resolution is a range/storage property, not an identity-by-identity
        # choice. Select it once so the compatibility response has one grid.
        effective = _select_resolution(conn, start, end, requested, point_budget)

        for identity in identities:
            if effective == "RAW":
                points = _query_raw(conn, identity, start, end, "RAW")
            elif effective == "HOURLY":
                points = _merge_hourly_with_raw(conn, identity, start, end)
            else:
                points = _query_rollup(conn, identity, start, end, effective)

            for point in points:
                bucket = point["bucketStart"]
                item = aggregates.setdefault(
                    bucket,
                    {
                        "voltageSum": 0.0,
                        "voltageCount": 0,
                        "currentSum": 0.0,
                        "currentCount": 0,
                        "powerSum": 0.0,
                        "powerCount": 0,
                        "energyDeltaKwh": 0.0,
                        "energyPresent": False,
                        "active": set(),
                    },
                )

                for metric_name, sum_key, count_key in (
                    ("voltage", "voltageSum", "voltageCount"),
                    ("current", "currentSum", "currentCount"),
                    ("power", "powerSum", "powerCount"),
                ):
                    metric = point.get(metric_name) or {}
                    count = int(metric.get("validCount") or 0)
                    value_sum = metric.get("sumValue")
                    if count > 0 and isinstance(value_sum, (int, float)) and math.isfinite(value_sum):
                        item[sum_key] += float(value_sum)
                        item[count_key] += count

                energy = point.get("energy") or {}
                delta = energy.get("energyDeltaKwh")
                point_energy_present = (
                    isinstance(delta, (int, float)) and math.isfinite(delta)
                )
                if point_energy_present:
                    item["energyDeltaKwh"] += float(delta)
                    item["energyPresent"] = True

                if (
                    int(point.get("observationCount") or 0) > 0
                    or point_energy_present
                ):
                    item["active"].add(identity)

    if not aggregates:
        raise HistoryQueryError("NO_DATA")

    def average(item, sum_key, count_key):
        count = item[count_key]
        return item[sum_key] / count if count > 0 else None

    return [
        {
            "observedAt": bucket,
            "voltageV": average(item, "voltageSum", "voltageCount"),
            "currentA": average(item, "currentSum", "currentCount"),
            "powerW": average(item, "powerSum", "powerCount"),
            "energyKwh": (
                item["energyDeltaKwh"] if item["energyPresent"] else None
            ),
            "activeBreakers": len(item["active"]),
        }
        for bucket, item in sorted(aggregates.items())
    ]

def parse_range(query):
    now = datetime.now(UTC)
    window = query.get("window", [None])[0]
    from_value = query.get("from", [None])[0]
    to_value = query.get("to", [None])[0]

    if window:
        if window not in WINDOWS:
            raise ValueError("unsupported window")
        return now - WINDOWS[window], now

    if not from_value or not to_value:
        raise ValueError("from/to or window required")
    try:
        start = datetime.fromisoformat(from_value.replace("Z", "+00:00"))
        end = datetime.fromisoformat(to_value.replace("Z", "+00:00"))
    except (AttributeError, ValueError):
        raise ValueError("invalid historical range")
    return _utc(start), _utc(end)
