import calendar
import hashlib
import json
import math
from collections import defaultdict
from datetime import datetime, timedelta, timezone

import psycopg
from psycopg.types.json import Jsonb


UTC = timezone.utc
ROLLUP_SCHEMA_VERSION = 1
FINAL_STATES = {"FINALIZED", "VERIFIED", "FROZEN"}


def _utc(value):
    if not isinstance(value, datetime) or value.tzinfo is None:
        raise ValueError("timezone-aware timestamp required")
    return value.astimezone(UTC)


def floor_hour(value):
    value = _utc(value)
    return value.replace(minute=0, second=0, microsecond=0)


def floor_day(value):
    value = _utc(value)
    return value.replace(hour=0, minute=0, second=0, microsecond=0)


def floor_month(value):
    value = _utc(value)
    return value.replace(day=1, hour=0, minute=0, second=0, microsecond=0)


def next_month(value):
    value = floor_month(value)
    year = value.year + (1 if value.month == 12 else 0)
    month = 1 if value.month == 12 else value.month + 1
    return value.replace(year=year, month=month)


def bucket_end(start, resolution):
    if resolution == "HOURLY":
        return start + timedelta(hours=1)
    if resolution == "DAILY":
        return start + timedelta(days=1)
    if resolution == "MONTHLY":
        return next_month(start)
    raise ValueError("invalid rollup resolution")


def bucket_start(value, resolution):
    if resolution == "HOURLY":
        return floor_hour(value)
    if resolution == "DAILY":
        return floor_day(value)
    if resolution == "MONTHLY":
        return floor_month(value)
    raise ValueError("invalid rollup resolution")


def _quality_counter():
    return {"GOOD": 0, "ESTIMATED": 0, "PARTIAL": 0}


def new_metric_stats():
    return {
        "firstValue": None,
        "firstAt": None,
        "lastValue": None,
        "lastAt": None,
        "minValue": None,
        "maxValue": None,
        "sumValue": 0.0,
        "sumSquares": 0.0,
        "validCount": 0,
        "metricPresentCount": 0,
        "qualityCounts": _quality_counter(),
    }


def add_metric(stats, value, at, quality):
    if value is None or not math.isfinite(float(value)):
        return
    value = float(value)
    iso = at.isoformat()
    stats["metricPresentCount"] += 1
    stats["validCount"] += 1
    stats["sumValue"] += value
    stats["sumSquares"] += value * value
    stats["qualityCounts"][quality] = stats["qualityCounts"].get(quality, 0) + 1
    if stats["firstAt"] is None or iso < stats["firstAt"]:
        stats["firstAt"] = iso
        stats["firstValue"] = value
    if stats["lastAt"] is None or iso > stats["lastAt"]:
        stats["lastAt"] = iso
        stats["lastValue"] = value
    stats["minValue"] = value if stats["minValue"] is None else min(stats["minValue"], value)
    stats["maxValue"] = value if stats["maxValue"] is None else max(stats["maxValue"], value)


def finalize_metric(stats):
    count = int(stats["validCount"])
    if count:
        avg = stats["sumValue"] / count
        variance = max(0.0, stats["sumSquares"] / count - avg * avg)
        stats["avgValue"] = avg
        stats["stddev"] = math.sqrt(variance)
    else:
        stats["avgValue"] = None
        stats["stddev"] = None
    return stats


def merge_metric(children):
    result = new_metric_stats()
    for child in children:
        if not child:
            continue
        result["metricPresentCount"] += int(child.get("metricPresentCount", 0))
        result["validCount"] += int(child.get("validCount", 0))
        result["sumValue"] += float(child.get("sumValue", 0.0))
        result["sumSquares"] += float(child.get("sumSquares", 0.0))
        for quality, count in (child.get("qualityCounts") or {}).items():
            result["qualityCounts"][quality] = result["qualityCounts"].get(quality, 0) + int(count)
        first_at = child.get("firstAt")
        if first_at and (result["firstAt"] is None or first_at < result["firstAt"]):
            result["firstAt"] = first_at
            result["firstValue"] = child.get("firstValue")
        last_at = child.get("lastAt")
        if last_at and (result["lastAt"] is None or last_at > result["lastAt"]):
            result["lastAt"] = last_at
            result["lastValue"] = child.get("lastValue")
        child_min = child.get("minValue")
        if child_min is not None:
            result["minValue"] = (
                float(child_min)
                if result["minValue"] is None
                else min(result["minValue"], float(child_min))
            )
        child_max = child.get("maxValue")
        if child_max is not None:
            result["maxValue"] = (
                float(child_max)
                if result["maxValue"] is None
                else max(result["maxValue"], float(child_max))
            )
    return finalize_metric(result)


def _provenance_key(data):
    canonical = {
        "sourceIdentity": data.get("sourceIdentity"),
        "deviceId": data.get("deviceId"),
        "shelfId": data.get("shelfId"),
        "frameId": data.get("frameId"),
        "panelId": data.get("panelId"),
        "rawPointId": data.get("rawPointId"),
        "calibrationVersion": data.get("calibrationVersion"),
        "authorityVersion": data.get("authorityVersion"),
        "epochId": data.get("epochId"),
    }
    return hashlib.sha256(
        json.dumps(canonical, sort_keys=True, separators=(",", ":")).encode()
    ).hexdigest()


def _new_energy():
    return {
        "lifetimeStartKwh": None,
        "lifetimeEndKwh": None,
        "energyDeltaKwh": 0.0,
        "reconciliationAdjustmentKwh": 0.0,
        "coveredSeconds": 0.0,
        "integratedIntervals": 0,
        "intervalPieces": 0,
        "gapIntervals": 0,
        "quality": "PARTIAL",
    }


def _power_at(p0, p1, total_seconds, offset_seconds):
    if total_seconds <= 0:
        return p1
    return p0 + (p1 - p0) * offset_seconds / total_seconds


def _energy_between(p0, p1, total_seconds, start_offset, end_offset):
    if end_offset <= start_offset or total_seconds <= 0:
        return 0.0
    a = _power_at(p0, p1, total_seconds, start_offset)
    b = _power_at(p0, p1, total_seconds, end_offset)
    return (a + b) / 2 * (end_offset - start_offset) / 3_600_000.0


def _event_pieces(event):
    (
        identity,
        source,
        integration_at,
        power_w,
        delta_kwh,
        disposition,
        calibration,
        interval_start,
        interval_start_power,
        lifetime_before,
        lifetime_after,
        epoch_id,
        authority_version,
        provenance,
    ) = event

    provenance = provenance or {}
    base = {
        "energyIdentityId": identity,
        "sourceIdentity": source,
        "deviceId": provenance.get("deviceId"),
        "shelfId": provenance.get("shelfId"),
        "frameId": provenance.get("frameId"),
        "panelId": provenance.get("panelId"),
        "rawPointId": provenance.get("rawPointId"),
        "calibrationVersion": calibration,
        "authorityVersion": authority_version or "SITE_MAPPER_VI_V1",
        "epochId": epoch_id or "EPOCH-0001",
    }

    if disposition not in ("INTEGRATED", "VALID_ZERO") or delta_kwh is None:
        if disposition == "GAP_REANCHOR":
            yield {
                **base,
                "bucketStart": floor_hour(integration_at),
                "deltaKwh": 0.0,
                "coveredSeconds": 0.0,
                "integratedInterval": 0,
                "intervalPiece": 0,
                "gapInterval": 1,
                "lifetimeStartKwh": lifetime_before,
                "lifetimeEndKwh": lifetime_after,
            }
        return

    if (
        interval_start is None
        or interval_start_power is None
        or power_w is None
        or integration_at <= interval_start
    ):
        return

    total_seconds = (integration_at - interval_start).total_seconds()
    cursor = interval_start
    accumulated = 0.0
    while cursor < integration_at:
        hour = floor_hour(cursor)
        boundary = min(hour + timedelta(hours=1), integration_at)
        start_offset = (cursor - interval_start).total_seconds()
        end_offset = (boundary - interval_start).total_seconds()
        piece_delta = _energy_between(
            abs(float(interval_start_power)),
            abs(float(power_w)),
            total_seconds,
            start_offset,
            end_offset,
        )
        life_start = (
            None
            if lifetime_before is None
            else float(lifetime_before) + accumulated
        )
        accumulated += piece_delta
        life_end = None if life_start is None else float(lifetime_before) + accumulated
        yield {
            **base,
            "bucketStart": hour,
            "deltaKwh": piece_delta,
            "coveredSeconds": end_offset - start_offset,
            "integratedInterval": 1 if boundary == integration_at else 0,
            "intervalPiece": 1,
            "gapInterval": 0,
            "lifetimeStartKwh": life_start,
            "lifetimeEndKwh": life_end,
        }
        cursor = boundary

    # Numerical guard: the exact split must reproduce the accepted P1 delta.
    if abs(accumulated - float(delta_kwh)) > max(1e-12, abs(float(delta_kwh)) * 1e-9):
        raise ValueError("energy boundary split does not reconcile")


def materialize_hourly(dsn, start, end, lifecycle="OPEN"):
    start = floor_hour(start)
    end = floor_hour(end)
    if end <= start:
        return {"rows": 0, "from": start.isoformat(), "to": end.isoformat()}

    groups = {}
    with psycopg.connect(dsn) as conn:
        events = conn.execute(
            """
            SELECT energy_identity_id, source_identity, integration_at, power_w,
              energy_delta_kwh, disposition, calibration_version,
              interval_start_at, interval_start_power_w,
              lifetime_before_kwh, lifetime_after_kwh,
              epoch_id, authority_version, provenance
            FROM telemetry_energy_events
            WHERE integration_at >= %s
              AND integration_at < %s
            ORDER BY integration_at, energy_identity_id
            """,
            (start - timedelta(days=1), end),
        ).fetchall()

        event_meta = {}
        for event in events:
            provenance = event[13] or {}
            event_meta[(event[0], event[1], event[2])] = {
                "epochId": event[11] or "EPOCH-0001",
                "authorityVersion": event[12] or "SITE_MAPPER_VI_V1",
                "provenance": provenance,
                "calibrationVersion": event[6],
            }

        samples = conn.execute(
            """
            SELECT observed_at, received_at, source_identity, device_id,
              shelf_id, frame_id, panel_id, breaker_id, raw_point_id,
              current_calibration_version, voltage_v, current_a, power_w
            FROM telemetry_samples
            WHERE observed_at >= %s AND observed_at < %s
            ORDER BY observed_at, breaker_id
            """,
            (start, end),
        ).fetchall()

        for row in samples:
            (
                observed_at,
                received_at,
                source,
                device,
                shelf,
                frame,
                panel,
                breaker,
                raw_point,
                calibration,
                voltage,
                current,
                power,
            ) = row
            meta = event_meta.get((breaker, source, received_at))
            epoch = (meta or {}).get("epochId", "EPOCH-0001")
            authority = (meta or {}).get("authorityVersion", "SITE_MAPPER_VI_V1")
            provenance = (meta or {}).get("provenance") or {}
            dimensions = {
                "energyIdentityId": breaker,
                "sourceIdentity": source,
                "deviceId": provenance.get("deviceId") or device,
                "shelfId": provenance.get("shelfId") or shelf,
                "frameId": provenance.get("frameId") or frame,
                "panelId": provenance.get("panelId") or panel,
                "rawPointId": provenance.get("rawPointId") or raw_point,
                "calibrationVersion": calibration,
                "authorityVersion": authority,
                "epochId": epoch,
            }
            key = (floor_hour(observed_at), breaker, _provenance_key(dimensions))
            group = groups.setdefault(
                key,
                {
                    **dimensions,
                    "bucketStart": key[0],
                    "provenanceKey": key[2],
                    "voltage": new_metric_stats(),
                    "current": new_metric_stats(),
                    "power": new_metric_stats(),
                    "energy": _new_energy(),
                    "observationCount": 0,
                },
            )
            group["observationCount"] += 1
            add_metric(group["voltage"], voltage, observed_at, "GOOD")
            add_metric(group["current"], current, observed_at, "GOOD")
            add_metric(group["power"], power, observed_at, "ESTIMATED")

        for event in events:
            for piece in _event_pieces(event):
                hour = piece["bucketStart"]
                if hour < start or hour >= end:
                    continue
                dimensions = {
                    k: piece.get(k)
                    for k in (
                        "energyIdentityId",
                        "sourceIdentity",
                        "deviceId",
                        "shelfId",
                        "frameId",
                        "panelId",
                        "rawPointId",
                        "calibrationVersion",
                        "authorityVersion",
                        "epochId",
                    )
                }
                pkey = _provenance_key(dimensions)
                key = (hour, piece["energyIdentityId"], pkey)
                group = groups.setdefault(
                    key,
                    {
                        **dimensions,
                        "bucketStart": hour,
                        "provenanceKey": pkey,
                        "voltage": new_metric_stats(),
                        "current": new_metric_stats(),
                        "power": new_metric_stats(),
                        "energy": _new_energy(),
                        "observationCount": 0,
                    },
                )
                energy = group["energy"]
                if (
                    energy["lifetimeStartKwh"] is None
                    and piece["lifetimeStartKwh"] is not None
                ):
                    energy["lifetimeStartKwh"] = float(piece["lifetimeStartKwh"])
                if piece["lifetimeEndKwh"] is not None:
                    energy["lifetimeEndKwh"] = float(piece["lifetimeEndKwh"])
                energy["energyDeltaKwh"] += float(piece["deltaKwh"])
                energy["coveredSeconds"] += float(piece["coveredSeconds"])
                energy["integratedIntervals"] += int(piece["integratedInterval"])
                energy["intervalPieces"] += int(piece["intervalPiece"])
                energy["gapIntervals"] += int(piece["gapInterval"])

        covered_buckets = set()
        for group in groups.values():
            for metric in ("voltage", "current", "power"):
                group[metric] = finalize_metric(group[metric])
            energy = group["energy"]
            energy["quality"] = (
                "PARTIAL"
                if energy["gapIntervals"] > 0
                or (
                    energy["energyDeltaKwh"] > 0
                    and energy["lifetimeStartKwh"] is None
                )
                else "GOOD"
            )
            _upsert_rollup(conn, "HOURLY", group, lifecycle)
            covered_buckets.add(group["bucketStart"])

        for covered in sorted(covered_buckets):
            _write_coverage(
                conn,
                "telemetry",
                "HOURLY",
                covered,
                bucket_end(covered, "HOURLY"),
                lifecycle,
            )

    return {"rows": len(groups), "from": start.isoformat(), "to": end.isoformat()}


def _merge_energy(children):
    result = _new_energy()
    ordered = sorted(children, key=lambda child: child["bucketStart"])
    for child in ordered:
        energy = child.get("energy") or {}
        if result["lifetimeStartKwh"] is None and energy.get("lifetimeStartKwh") is not None:
            result["lifetimeStartKwh"] = float(energy["lifetimeStartKwh"])
        if energy.get("lifetimeEndKwh") is not None:
            result["lifetimeEndKwh"] = float(energy["lifetimeEndKwh"])
        result["energyDeltaKwh"] += float(energy.get("energyDeltaKwh", 0.0))
        result["reconciliationAdjustmentKwh"] += float(
            energy.get("reconciliationAdjustmentKwh", 0.0)
        )
        result["coveredSeconds"] += float(energy.get("coveredSeconds", 0.0))
        result["integratedIntervals"] += int(energy.get("integratedIntervals", 0))
        result["intervalPieces"] += int(energy.get("intervalPieces", 0))
        result["gapIntervals"] += int(energy.get("gapIntervals", 0))
    result["quality"] = (
        "PARTIAL"
        if any((child.get("energy") or {}).get("quality") != "GOOD" for child in ordered)
        else "GOOD"
    )
    return result


def materialize_coarse(dsn, resolution, start, end, lifecycle="OPEN"):
    if resolution not in ("DAILY", "MONTHLY"):
        raise ValueError("coarse rollup must be DAILY or MONTHLY")
    source_resolution = "HOURLY" if resolution == "DAILY" else "DAILY"
    source_table = (
        "telemetry_rollup_hourly"
        if source_resolution == "HOURLY"
        else "telemetry_rollup_daily"
    )
    start = bucket_start(start, resolution)
    end = bucket_start(end, resolution)
    if end <= start:
        return {"rows": 0, "from": start.isoformat(), "to": end.isoformat()}

    with psycopg.connect(dsn) as conn:
        rows = conn.execute(
            f"""
            SELECT bucket_start, bucket_end, energy_identity_id, provenance_key,
              source_identity, device_id, shelf_id, frame_id, panel_id,
              raw_point_id, calibration_version, authority_version, epoch_id,
              voltage_stats, current_stats, power_stats, energy_stats,
              observation_count, quality_counts, lifecycle
            FROM {source_table}
            WHERE bucket_start >= %s AND bucket_start < %s
              AND lifecycle IN ('FINALIZED','VERIFIED','FROZEN')
            ORDER BY bucket_start, energy_identity_id, provenance_key
            """,
            (start, end),
        ).fetchall()

        grouped = defaultdict(list)
        for row in rows:
            parent_start = bucket_start(row[0], resolution)
            grouped[(parent_start, row[2], row[3])].append(
                {
                    "bucketStart": row[0],
                    "bucketEnd": row[1],
                    "energyIdentityId": row[2],
                    "provenanceKey": row[3],
                    "sourceIdentity": row[4],
                    "deviceId": row[5],
                    "shelfId": row[6],
                    "frameId": row[7],
                    "panelId": row[8],
                    "rawPointId": row[9],
                    "calibrationVersion": row[10],
                    "authorityVersion": row[11],
                    "epochId": row[12],
                    "voltage": row[13],
                    "current": row[14],
                    "power": row[15],
                    "energy": row[16],
                    "observationCount": int(row[17]),
                    "qualityCounts": row[18] or {},
                    "lifecycle": row[19],
                }
            )

        count = 0
        covered_buckets = set()
        for (parent_start, identity, pkey), children in grouped.items():
            if not children:
                continue
            first = children[0]
            group = {
                "bucketStart": parent_start,
                "energyIdentityId": identity,
                "provenanceKey": pkey,
                "sourceIdentity": first["sourceIdentity"],
                "deviceId": first["deviceId"],
                "shelfId": first["shelfId"],
                "frameId": first["frameId"],
                "panelId": first["panelId"],
                "rawPointId": first["rawPointId"],
                "calibrationVersion": first["calibrationVersion"],
                "authorityVersion": first["authorityVersion"],
                "epochId": first["epochId"],
                "voltage": merge_metric([child["voltage"] for child in children]),
                "current": merge_metric([child["current"] for child in children]),
                "power": merge_metric([child["power"] for child in children]),
                "energy": _merge_energy(children),
                "observationCount": sum(child["observationCount"] for child in children),
            }
            _upsert_rollup(conn, resolution, group, lifecycle)
            covered_buckets.add(parent_start)
            count += 1

        for covered in sorted(covered_buckets):
            _write_coverage(
                conn,
                "telemetry",
                resolution,
                covered,
                bucket_end(covered, resolution),
                lifecycle,
            )

    return {"rows": count, "from": start.isoformat(), "to": end.isoformat()}


def _upsert_rollup(conn, resolution, group, lifecycle):
    table = {
        "HOURLY": "telemetry_rollup_hourly",
        "DAILY": "telemetry_rollup_daily",
        "MONTHLY": "telemetry_rollup_monthly",
    }[resolution]
    start = group["bucketStart"]
    end = bucket_end(start, resolution)
    quality_counts = {
        "voltage": (group["voltage"] or {}).get("qualityCounts", {}),
        "current": (group["current"] or {}).get("qualityCounts", {}),
        "power": (group["power"] or {}).get("qualityCounts", {}),
        "energy": {"PARTIAL": 1}
        if (group["energy"] or {}).get("quality") == "PARTIAL"
        else {"GOOD": 1},
    }
    conn.execute(
        f"""
        INSERT INTO {table} (
          bucket_start, bucket_end, energy_identity_id, provenance_key,
          source_identity, device_id, shelf_id, frame_id, panel_id, raw_point_id,
          calibration_version, authority_version, epoch_id,
          voltage_stats, current_stats, power_stats, energy_stats,
          observation_count, quality_counts, schema_version, lifecycle,
          source_watermark_at, updated_at
        ) VALUES (
          %s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,NOW()
        )
        ON CONFLICT (bucket_start, energy_identity_id, provenance_key)
        DO UPDATE SET
          bucket_end = EXCLUDED.bucket_end,
          voltage_stats = EXCLUDED.voltage_stats,
          current_stats = EXCLUDED.current_stats,
          power_stats = EXCLUDED.power_stats,
          energy_stats = EXCLUDED.energy_stats,
          observation_count = EXCLUDED.observation_count,
          quality_counts = EXCLUDED.quality_counts,
          source_watermark_at = EXCLUDED.source_watermark_at,
          lifecycle = CASE
            WHEN {table}.lifecycle = 'FROZEN' THEN {table}.lifecycle
            ELSE EXCLUDED.lifecycle
          END,
          revision = {table}.revision + 1,
          updated_at = NOW()
        WHERE {table}.lifecycle <> 'FROZEN'
        """,
        (
            start,
            end,
            group["energyIdentityId"],
            group["provenanceKey"],
            group["sourceIdentity"],
            group.get("deviceId"),
            group.get("shelfId"),
            group.get("frameId"),
            group.get("panelId"),
            group.get("rawPointId"),
            group.get("calibrationVersion"),
            group.get("authorityVersion") or "SITE_MAPPER_VI_V1",
            group.get("epochId") or "EPOCH-0001",
            Jsonb(group["voltage"]),
            Jsonb(group["current"]),
            Jsonb(group["power"]),
            Jsonb(group["energy"]),
            int(group.get("observationCount", 0)),
            Jsonb(quality_counts),
            ROLLUP_SCHEMA_VERSION,
            lifecycle,
            end,
        ),
    )


def _write_coverage(conn, dataset, resolution, start, end, lifecycle):
    conn.execute(
        """
        INSERT INTO telemetry_history_coverage (
          dataset, resolution, range_start, range_end, lifecycle, metadata, updated_at
        ) VALUES (%s,%s,%s,%s,%s,%s,NOW())
        ON CONFLICT (dataset, resolution, range_start, range_end)
        DO UPDATE SET
          lifecycle = EXCLUDED.lifecycle,
          metadata = EXCLUDED.metadata,
          revision = telemetry_history_coverage.revision + 1,
          updated_at = NOW()
        """,
        (
            dataset,
            resolution,
            start,
            end,
            lifecycle,
            Jsonb({"schemaVersion": ROLLUP_SCHEMA_VERSION}),
        ),
    )


def advance_lifecycle(dsn, resolution, start, end, target):
    if resolution not in ("HOURLY", "DAILY", "MONTHLY"):
        raise ValueError("invalid resolution")
    if target not in ("FINALIZED", "VERIFIED", "FROZEN"):
        raise ValueError("invalid lifecycle target")
    table = {
        "HOURLY": "telemetry_rollup_hourly",
        "DAILY": "telemetry_rollup_daily",
        "MONTHLY": "telemetry_rollup_monthly",
    }[resolution]
    start = bucket_start(start, resolution)
    end = bucket_start(end, resolution)
    stamp = {
        "FINALIZED": "finalized_at",
        "VERIFIED": "verified_at",
        "FROZEN": "frozen_at",
    }[target]

    with psycopg.connect(dsn) as conn:
        allowed_source = {
            "FINALIZED": ("OPEN", "FINALIZED"),
            "VERIFIED": ("FINALIZED", "VERIFIED"),
            "FROZEN": ("VERIFIED", "FROZEN"),
        }[target]
        invalid = conn.execute(
            f"""
            SELECT count(*)
            FROM {table}
            WHERE bucket_start >= %s AND bucket_start < %s
              AND lifecycle <> ALL(%s)
            """,
            (start, end, list(allowed_source)),
        ).fetchone()[0]
        if invalid:
            raise ValueError("invalid rollup lifecycle transition")

        if target in ("VERIFIED", "FROZEN"):
            rows = conn.execute(
                f"""
                SELECT voltage_stats, current_stats, power_stats, energy_stats
                FROM {table}
                WHERE bucket_start >= %s AND bucket_start < %s
                """,
                (start, end),
            ).fetchall()
            if not rows:
                raise ValueError("no rollups in lifecycle range")
            for row in rows:
                for stats in row[:3]:
                    if stats and int(stats.get("validCount", 0)) > 0:
                        avg = stats.get("avgValue")
                        mn = stats.get("minValue")
                        mx = stats.get("maxValue")
                        if avg is None or mn is None or mx is None or not (mn <= avg <= mx):
                            raise ValueError("rollup metric integrity failure")
                energy = row[3] or {}
                if float(energy.get("energyDeltaKwh", 0)) < 0:
                    raise ValueError("negative rollup energy")
                if float(energy.get("coveredSeconds", 0)) < 0:
                    raise ValueError("negative rollup coverage")

        conn.execute(
            f"""
            UPDATE {table}
            SET lifecycle = %s, {stamp} = NOW(), updated_at = NOW()
            WHERE bucket_start >= %s
              AND bucket_start < %s
              AND lifecycle = ANY(%s)
            """,
            (target, start, end, list(allowed_source)),
        )
        covered = conn.execute(
            f"""
            SELECT DISTINCT bucket_start, bucket_end
            FROM {table}
            WHERE bucket_start >= %s AND bucket_start < %s
              AND lifecycle = %s
            ORDER BY bucket_start
            """,
            (start, end, target),
        ).fetchall()
        for bucket_start_value, bucket_end_value in covered:
            _write_coverage(
                conn,
                "telemetry",
                resolution,
                bucket_start_value,
                bucket_end_value,
                target,
            )
    return {"resolution": resolution, "from": start.isoformat(), "to": end.isoformat(), "lifecycle": target}
