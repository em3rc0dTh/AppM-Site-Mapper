import hashlib
import json
import math
from datetime import datetime, timezone

import psycopg
from psycopg.types.json import Jsonb
from history_router import record_watermark


POWER_FORMULA = "DC_V_X_I"
ENERGY_FORMULA = "TRAPEZOIDAL_DC_POWER"


class CanonicalConflict(Exception):
    pass


def _record(value):
    return value if isinstance(value, dict) else None


def _text(value):
    return value.strip() if isinstance(value, str) and value.strip() else None


def _number(value):
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)) and math.isfinite(float(value)):
        return float(value)
    return None


def _timestamp(value):
    if not isinstance(value, str):
        return None
    try:
        result = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    return result if result.tzinfo is not None else None


def _iso(value):
    return value.isoformat() if isinstance(value, datetime) else value


def _metric(raw, unit):
    value = _record(raw)
    if value is None or value.get("unit") != unit:
        return None
    numeric = _number(value.get("value"))
    observed = _timestamp(value.get("observedAt"))
    if numeric is None or observed is None:
        return None
    return {
        "value": numeric,
        "observedAt": observed,
        "raw": value,
    }


def _breaker_metric(raw):
    value = _record(raw)
    if value is None:
        return None
    numeric = _number(value.get("value"))
    observed = _timestamp(value.get("observedAt"))
    if numeric is None or observed is None:
        return None
    return {
        "value": numeric,
        "observedAt": observed,
        "raw": value,
    }


def _event_key(sample, energy_identity_id, source_identity, received_at):
    message_id = _text(sample.get("messageId"))
    if message_id:
        material = f"message:{source_identity}:{message_id}:{energy_identity_id}"
    else:
        source_observed = _text(sample.get("sourceObservedAt")) or ""
        material = (
            f"fallback:{source_identity}:{energy_identity_id}:"
            f"{received_at.isoformat()}:{source_observed}"
        )
    return hashlib.sha256(material.encode("utf-8")).hexdigest()


def _reused_message_event_key(source_identity, message_id, energy_identity_id, observed_at):
    # A versioned, unambiguous key for later observations sharing a legacy msgid.
    material = json.dumps(
        [
            "bfdb-message-observation-v2",
            source_identity,
            message_id,
            energy_identity_id,
            observed_at.astimezone(timezone.utc).isoformat(),
        ],
        separators=(",", ":"),
        ensure_ascii=True,
    )
    return hashlib.sha256(material.encode("utf-8")).hexdigest()


def _payload_hash(
    energy_identity_id,
    source_identity,
    integration_at,
    observed_at,
    voltage_v,
    current_a,
    calibration_version,
    max_gap_seconds,
    provenance,
):
    payload = {
        "energyIdentityId": energy_identity_id,
        "sourceIdentity": source_identity,
        "integrationAt": integration_at.isoformat(),
        "observedAt": observed_at.isoformat(),
        "voltageV": voltage_v,
        "currentA": current_a,
        "calibrationVersion": calibration_version,
        "maxGapSeconds": max_gap_seconds,
        "authorityVersion": "SITE_MAPPER_VI_V1",
    }
    return hashlib.sha256(
        json.dumps(payload, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()
    ).hexdigest()


def _legacy_candidate_from_sample(sample, energy_identity_id):
    if not isinstance(sample, dict):
        return None

    if sample.get("targetId") == energy_identity_id:
        reported = _record(sample.get("reported")) or {}
        energy = _record(reported.get("energyKwh"))
        if (
            energy
            and energy.get("origin") == "DERIVED"
            and energy.get("formula") == ENERGY_FORMULA
        ):
            energy_value = _number(energy.get("value"))
            if energy_value is not None and energy_value >= 0:
                power = _record(reported.get("powerW"))
                power_value = (
                    _number(power.get("value"))
                    if power
                    and power.get("origin") == "DERIVED"
                    and power.get("formula") == POWER_FORMULA
                    else None
                )
                received = _timestamp(sample.get("receivedAt"))
                observed = _timestamp(energy.get("observedAt")) or received
                current = _record(reported.get("currentA"))
                return {
                    "energyKwh": energy_value,
                    "powerW": abs(power_value) if power_value is not None else None,
                    "receivedAt": received,
                    "observedAt": observed,
                    "calibrationVersion": _text(
                        current.get("calibrationVersion") if current else None
                    ),
                }

    readings = sample.get("breakerReadings")
    if isinstance(readings, list):
        for raw_reading in readings:
            reading = _record(raw_reading)
            if reading is None or reading.get("breakerId") != energy_identity_id:
                continue
            metrics = _record(reading.get("metrics")) or {}
            energy = _record(metrics.get("energyKwh"))
            if (
                not energy
                or energy.get("origin") != "DERIVED"
                or energy.get("formula") != ENERGY_FORMULA
            ):
                continue
            energy_value = _number(energy.get("value"))
            if energy_value is None or energy_value < 0:
                continue
            power = _record(metrics.get("powerW"))
            power_value = (
                _number(power.get("value"))
                if power
                and power.get("origin") == "DERIVED"
                and power.get("formula") == POWER_FORMULA
                else None
            )
            current = _record(metrics.get("currentA"))
            received = _timestamp(reading.get("receivedAt")) or _timestamp(
                sample.get("receivedAt")
            )
            observed = _timestamp(energy.get("observedAt")) or received
            return {
                "energyKwh": energy_value,
                "powerW": abs(power_value) if power_value is not None else None,
                "receivedAt": received,
                "observedAt": observed,
                "calibrationVersion": _text(
                    current.get("calibrationVersion") if current else None
                ),
            }
    return None


def legacy_energy_baseline_before(conn, energy_identity_id, source_identity, before):
    direct = conn.execute(
        """
        SELECT sample
        FROM telemetry_entity_samples
        WHERE target_id = %s
          AND source_identity = %s
          AND received_at < %s
        ORDER BY received_at DESC
        LIMIT 100
        """,
        (energy_identity_id, source_identity, before),
    ).fetchall()
    for row in direct:
        candidate = _legacy_candidate_from_sample(row[0], energy_identity_id)
        if candidate:
            return candidate

    parents = conn.execute(
        """
        SELECT sample
        FROM telemetry_entity_samples AS s
        WHERE source_identity = %s
          AND received_at < %s
          AND EXISTS (
            SELECT 1
            FROM jsonb_array_elements(
              CASE
                WHEN jsonb_typeof(s.sample->'breakerReadings') = 'array'
                THEN s.sample->'breakerReadings'
                ELSE '[]'::jsonb
              END
            ) AS reading
            WHERE reading->>'breakerId' = %s
          )
        ORDER BY received_at DESC
        LIMIT 500
        """,
        (source_identity, before, energy_identity_id),
    ).fetchall()
    for row in parents:
        candidate = _legacy_candidate_from_sample(row[0], energy_identity_id)
        if candidate:
            return candidate
    return None


def _legacy_energy_baseline(conn, energy_identity_id, source_identity):
    direct = conn.execute(
        """
        SELECT sample
        FROM telemetry_entity_samples
        WHERE target_id = %s
          AND source_identity = %s
        ORDER BY received_at DESC
        LIMIT 20
        """,
        (energy_identity_id, source_identity),
    ).fetchall()
    for row in direct:
        candidate = _legacy_candidate_from_sample(row[0], energy_identity_id)
        if candidate:
            return candidate

    parents = conn.execute(
        """
        SELECT sample
        FROM telemetry_entity_samples
        WHERE source_identity = %s
          AND sample ? 'breakerReadings'
        ORDER BY received_at DESC
        LIMIT 200
        """,
        (source_identity,),
    ).fetchall()
    for row in parents:
        candidate = _legacy_candidate_from_sample(row[0], energy_identity_id)
        if candidate:
            return candidate
    return None


def _legacy_evidence_exists(conn, energy_identity_id, source_identity):
    row = conn.execute(
        """
        SELECT 1
        FROM telemetry_samples
        WHERE source_identity = %s
          AND breaker_id = %s
        LIMIT 1
        """,
        (source_identity, energy_identity_id),
    ).fetchone()
    if row:
        return True
    row = conn.execute(
        """
        SELECT 1
        FROM telemetry_entity_samples AS s
        WHERE s.source_identity = %s
          AND (
            s.target_id = %s
            OR EXISTS (
              SELECT 1
              FROM jsonb_array_elements(
                CASE
                  WHEN jsonb_typeof(s.sample->'breakerReadings') = 'array'
                  THEN s.sample->'breakerReadings'
                  ELSE '[]'::jsonb
                END
              ) AS reading
              WHERE reading->>'breakerId' = %s
            )
          )
        LIMIT 1
        """,
        (source_identity, energy_identity_id, energy_identity_id),
    ).fetchone()
    return row is not None


def _state_row(conn, energy_identity_id):
    return conn.execute(
        """
        SELECT baseline_status, epoch_id, authority_version, source_identity,
          last_event_key, last_integration_at, last_observed_at, last_received_at,
          last_power_w, energy_lifetime_kwh, pending_energy_kwh,
          covered_seconds, integrated_intervals, gap_intervals, quality,
          calibration_version
        FROM telemetry_energy_state
        WHERE energy_identity_id = %s
        FOR UPDATE
        """,
        (energy_identity_id,),
    ).fetchone()


def _insert_initial_state(conn, energy_identity_id, source_identity):
    candidate = _legacy_energy_baseline(conn, energy_identity_id, source_identity)
    if candidate:
        conn.execute(
            """
            INSERT INTO telemetry_energy_state (
              energy_identity_id, baseline_status, source_identity,
              last_integration_at, last_observed_at, last_received_at,
              last_power_w, energy_lifetime_kwh, quality, calibration_version
            ) VALUES (
              %s, 'CERTIFIED', %s, %s, %s, %s, %s, %s, 'VALID', %s
            )
            ON CONFLICT DO NOTHING
            """,
            (
                energy_identity_id,
                source_identity,
                candidate["receivedAt"],
                candidate["observedAt"],
                candidate["receivedAt"],
                candidate["powerW"],
                candidate["energyKwh"],
                candidate["calibrationVersion"],
            ),
        )
        return

    if _legacy_evidence_exists(conn, energy_identity_id, source_identity):
        conn.execute(
            """
            INSERT INTO telemetry_energy_state (
              energy_identity_id, baseline_status, source_identity,
              energy_lifetime_kwh, quality
            ) VALUES (%s, 'RECONCILIATION_REQUIRED', %s, NULL, 'RECONCILIATION_REQUIRED')
            ON CONFLICT DO NOTHING
            """,
            (energy_identity_id, source_identity),
        )
        return

    conn.execute(
        """
        INSERT INTO telemetry_energy_state (
          energy_identity_id, baseline_status, source_identity,
          energy_lifetime_kwh, quality
        ) VALUES (%s, 'CERTIFIED', %s, 0, 'PARTIAL')
        ON CONFLICT DO NOTHING
        """,
        (energy_identity_id, source_identity),
    )


def _state_result(row, disposition, power_w, delta_kwh):
    return {
        "baselineStatus": row[0],
        "epochId": row[1],
        "authorityVersion": row[2],
        "sourceIdentity": row[3],
        "lastIntegrationAt": _iso(row[5]),
        "lastObservedAt": _iso(row[6]),
        "lastReceivedAt": _iso(row[7]),
        "powerW": power_w,
        "energyLifetimeKwh": None if row[9] is None else float(row[9]),
        "pendingEnergyKwh": float(row[10]),
        "coveredSeconds": float(row[11]),
        "integratedIntervals": int(row[12]),
        "gapIntervals": int(row[13]),
        "quality": row[14],
        "calibrationVersion": row[15],
        "disposition": disposition,
        "energyDeltaKwh": delta_kwh,
    }


def project_energy(
    conn,
    sample,
    energy_identity_id,
    source_identity,
    integration_at,
    observed_at,
    voltage_v,
    current_a,
    calibration_version,
    max_gap_seconds,
    provenance=None,
):
    event_key = _event_key(sample, energy_identity_id, source_identity, integration_at)
    payload_hash = _payload_hash(
        energy_identity_id,
        source_identity,
        integration_at,
        observed_at,
        voltage_v,
        current_a,
        calibration_version,
        max_gap_seconds,
        provenance,
    )
    power_w = (
        abs(voltage_v * current_a)
        if voltage_v is not None and current_a is not None
        else None
    )

    # Lock the established accumulator before resolving an event-key collision.
    # Parent/point projections and concurrent retries must share the same decision.
    row = _state_row(conn, energy_identity_id)

    def event_at(key):
        return conn.execute(
            """
            SELECT payload_hash, disposition, energy_delta_kwh, observed_at
            FROM telemetry_energy_events
            WHERE energy_identity_id = %s AND event_key = %s
            """,
            (energy_identity_id, key),
        ).fetchone()

    existing = event_at(event_key)
    reused_message_id = False
    if existing and existing[0] != payload_hash:
        # The field BFDB counter can restart or wrap. Retain the original key
        # and every historical row. Only a distinct, forward, clock-consistent
        # source observation may get a scoped alternative key.
        source_observed = _timestamp(sample.get("sourceObservedAt"))
        message_id = _text(sample.get("messageId"))
        if (
            sample.get("protocol") != "BFDB"
            or message_id is None
            or source_observed is None
            or source_observed != observed_at
            or observed_at <= existing[3]
            or abs((integration_at - observed_at).total_seconds()) > 30
        ):
            raise CanonicalConflict("CANONICAL_EVENT_CONFLICT")
        event_key = _reused_message_event_key(
            source_identity, message_id, energy_identity_id, observed_at
        )
        existing = event_at(event_key)
        reused_message_id = True

    if existing:
        if existing[0] != payload_hash:
            raise CanonicalConflict("CANONICAL_EVENT_CONFLICT")
        if row is None:
            raise RuntimeError("canonical energy state missing for committed event")
        return _state_result(
            row,
            existing[1],
            power_w,
            None if existing[2] is None else float(existing[2]),
        )

    # Do not turn delayed/replayed data into new energy merely because the
    # receipt time is fresh. The original anchor must exist and move forward.
    if reused_message_id and (
        row is None
        or row[3] != source_identity
        or row[5] is None
        or row[6] is None
        or integration_at <= row[5]
        or observed_at <= row[6]
    ):
        raise CanonicalConflict("CANONICAL_EVENT_CONFLICT")
    if row is None:
        _insert_initial_state(conn, energy_identity_id, source_identity)
        row = _state_row(conn, energy_identity_id)
    if row is None:
        raise RuntimeError("canonical energy state initialization failed")

    previous_source = row[3]
    previous_at = row[5]
    previous_power = row[8]
    lifetime = None if row[9] is None else float(row[9])
    pending = float(row[10])
    covered = float(row[11])
    intervals = int(row[12])
    gaps = int(row[13])
    previous_calibration = row[15]

    delta_kwh = None
    disposition = "FIRST_ANCHOR"
    should_advance = True
    lifetime_before = lifetime
    interval_start_at = None
    interval_start_power_w = None

    if previous_at is not None and integration_at <= previous_at:
        disposition = "OUT_OF_ORDER"
        should_advance = False
    elif power_w is None:
        disposition = "INVALID_ANCHOR"
    elif previous_at is None:
        disposition = "FIRST_ANCHOR"
    elif previous_source and previous_source != source_identity:
        disposition = "SOURCE_BOUNDARY"
    elif previous_calibration != calibration_version:
        disposition = "CALIBRATION_BOUNDARY"
    else:
        delta_seconds = (integration_at - previous_at).total_seconds()
        if delta_seconds > max_gap_seconds:
            disposition = "GAP_REANCHOR"
            gaps += 1
        elif previous_power is None:
            disposition = "INVALID_ANCHOR"
        elif delta_seconds > 0:
            interval_start_at = previous_at
            interval_start_power_w = abs(float(previous_power))
            delta_kwh = (
                (abs(float(previous_power)) + abs(power_w))
                / 2
                * delta_seconds
                / 3_600_000.0
            )
            if not math.isfinite(delta_kwh) or delta_kwh < 0:
                raise ValueError("invalid canonical energy delta")
            covered += delta_seconds
            intervals += 1
            if lifetime is None:
                pending += delta_kwh
                disposition = "RECONCILIATION_PENDING"
            else:
                lifetime += delta_kwh
                disposition = "VALID_ZERO" if delta_kwh == 0 else "INTEGRATED"

    conn.execute(
        """
        INSERT INTO telemetry_energy_events (
          energy_identity_id, event_key, payload_hash, source_identity,
          integration_at, observed_at, received_at, power_w,
          energy_delta_kwh, disposition, calibration_version,
          interval_start_at, interval_start_power_w,
          lifetime_before_kwh, lifetime_after_kwh,
          epoch_id, authority_version, provenance
        ) VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)
        """,
        (
            energy_identity_id,
            event_key,
            payload_hash,
            source_identity,
            integration_at,
            observed_at,
            integration_at,
            power_w,
            delta_kwh,
            disposition,
            calibration_version,
            interval_start_at,
            interval_start_power_w,
            lifetime_before,
            lifetime,
            row[1],
            row[2],
            Jsonb(provenance or {}),
        ),
    )

    if should_advance:
        quality = (
            "RECONCILIATION_REQUIRED"
            if row[0] == "RECONCILIATION_REQUIRED"
            else ("VALID" if disposition in ("INTEGRATED", "VALID_ZERO") else "PARTIAL")
        )
        conn.execute(
            """
            UPDATE telemetry_energy_state
            SET source_identity = %s,
              last_event_key = %s,
              last_integration_at = %s,
              last_observed_at = %s,
              last_received_at = %s,
              last_power_w = %s,
              energy_lifetime_kwh = %s,
              pending_energy_kwh = %s,
              covered_seconds = %s,
              integrated_intervals = %s,
              gap_intervals = %s,
              quality = %s,
              calibration_version = %s,
              updated_at = NOW()
            WHERE energy_identity_id = %s
            """,
            (
                source_identity,
                event_key,
                integration_at,
                observed_at,
                integration_at,
                power_w,
                lifetime,
                pending,
                covered,
                intervals,
                gaps,
                quality,
                calibration_version,
                energy_identity_id,
            ),
        )

    final_row = _state_row(conn, energy_identity_id)
    return _state_result(final_row, disposition, power_w, delta_kwh)


def _metric_newer(old, incoming):
    if not isinstance(incoming, dict):
        return incoming
    if not isinstance(old, dict):
        return incoming
    incoming_at = _timestamp(incoming.get("observedAt"))
    old_at = _timestamp(old.get("observedAt"))
    if incoming_at is not None and old_at is not None and incoming_at < old_at:
        return old
    result = dict(old)
    result.update(incoming)
    return result


def _merge_reported(old, incoming):
    result = dict(old or {})
    for key, value in (incoming or {}).items():
        result[key] = _metric_newer(result.get(key), value)
    return result


def _merge_breaker_reading(old, incoming):
    result = dict(old)
    result.update(incoming)
    old_metrics = _record(old.get("metrics")) or {}
    incoming_metrics = _record(incoming.get("metrics")) or {}
    metrics = dict(old_metrics)
    for key, value in incoming_metrics.items():
        metrics[key] = _metric_newer(metrics.get(key), value)
    result["metrics"] = metrics

    old_state = _record(old.get("state"))
    incoming_state = _record(incoming.get("state"))
    if old_state and incoming_state:
        old_at = _timestamp(old_state.get("observedAt"))
        incoming_at = _timestamp(incoming_state.get("observedAt"))
        if old_at is not None and incoming_at is not None and incoming_at < old_at:
            result["state"] = old_state

    old_received = _timestamp(old.get("receivedAt"))
    incoming_received = _timestamp(incoming.get("receivedAt"))
    if old_received and incoming_received and incoming_received < old_received:
        result["receivedAt"] = old.get("receivedAt")
    return result


def _merge_current_sample(old, incoming):
    if not isinstance(old, dict):
        return incoming
    old_received = _timestamp(old.get("receivedAt"))
    incoming_received = _timestamp(incoming.get("receivedAt"))
    base = dict(old)
    if (
        old_received is None
        or incoming_received is None
        or incoming_received >= old_received
    ):
        for key, value in incoming.items():
            if key not in ("reported", "breakerReadings"):
                base[key] = value

    base["reported"] = _merge_reported(
        _record(old.get("reported")) or {},
        _record(incoming.get("reported")) or {},
    )

    by_id = {}
    order = []
    for reading in old.get("breakerReadings") or []:
        if isinstance(reading, dict) and _text(reading.get("breakerId")):
            breaker_id = reading["breakerId"]
            by_id[breaker_id] = reading
            order.append(breaker_id)
    for reading in incoming.get("breakerReadings") or []:
        if not isinstance(reading, dict) or not _text(reading.get("breakerId")):
            continue
        breaker_id = reading["breakerId"]
        if breaker_id not in order:
            order.append(breaker_id)
        by_id[breaker_id] = (
            _merge_breaker_reading(by_id[breaker_id], reading)
            if breaker_id in by_id
            else reading
        )
    if order:
        base["breakerReadings"] = [by_id[breaker_id] for breaker_id in order]

    if old_received and incoming_received and incoming_received < old_received:
        base["receivedAt"] = old.get("receivedAt")
    return base


def upsert_current_state(conn, sample):
    target_id = _text(sample.get("targetId"))
    target_type = sample.get("targetType")
    source_identity = _text(sample.get("sourceIdentity"))
    binding_id = _text(sample.get("bindingId"))
    received_at = _timestamp(sample.get("receivedAt"))
    if (
        not target_id
        or target_type not in ("DEVICE", "EQUIPMENT", "ACCESS_PORT")
        or not source_identity
        or not binding_id
        or received_at is None
    ):
        raise ValueError("invalid canonical current sample")

    row = conn.execute(
        """
        SELECT sample
        FROM telemetry_current_state
        WHERE target_id = %s AND target_type = %s
          AND source_identity = %s AND binding_id = %s
        FOR UPDATE
        """,
        (target_id, target_type, source_identity, binding_id),
    ).fetchone()
    merged = _merge_current_sample(row[0], sample) if row else sample
    merged_received = _timestamp(merged.get("receivedAt")) or received_at
    conn.execute(
        """
        INSERT INTO telemetry_current_state (
          target_id, target_type, source_identity, binding_id,
          received_at, sample, updated_at
        ) VALUES (%s,%s,%s,%s,%s,%s,NOW())
        ON CONFLICT (target_id, target_type, source_identity, binding_id)
        DO UPDATE SET
          received_at = EXCLUDED.received_at,
          sample = EXCLUDED.sample,
          updated_at = NOW()
        """,
        (
            target_id,
            target_type,
            source_identity,
            binding_id,
            merged_received,
            Jsonb(merged),
        ),
    )
    return merged


def _derived_metric(value, observed_at, formula, quality):
    return {
        "value": value,
        "observedAt": observed_at.isoformat(),
        "origin": "DERIVED",
        "formula": formula,
        "quality": quality,
    }


def _canonicalize_equipment_reported(conn, sample, max_gap_seconds):
    if sample.get("targetType") != "EQUIPMENT":
        return
    reported = _record(sample.get("reported"))
    if reported is None:
        return
    voltage = _metric(reported.get("voltageV"), "V")
    current = _metric(reported.get("currentA"), "A")
    if voltage is None or current is None or voltage["observedAt"] != current["observedAt"]:
        return
    source_identity = _text(sample.get("sourceIdentity"))
    target_id = _text(sample.get("targetId"))
    received_at = _timestamp(sample.get("receivedAt"))
    if not source_identity or not target_id or received_at is None:
        return
    calibration_version = _text(
        current["raw"].get("calibrationVersion")
    )
    result = project_energy(
        conn,
        sample,
        target_id,
        source_identity,
        received_at,
        voltage["observedAt"],
        voltage["value"],
        current["value"],
        calibration_version,
        max_gap_seconds,
        {
            "deviceId": _text(sample.get("entityId")),
            "rawPointId": _text(sample.get("sourcePointId")),
            "modbusPointId": _text(sample.get("modbusPointId")),
            "targetType": "EQUIPMENT",
        },
    )
    reported["powerW"] = {
        **_derived_metric(
            result["powerW"],
            voltage["observedAt"],
            POWER_FORMULA,
            "ESTIMATED",
        ),
        "unit": "W",
    }
    if result["energyLifetimeKwh"] is not None:
        reported["energyKwh"] = {
            **_derived_metric(
                result["energyLifetimeKwh"],
                voltage["observedAt"],
                ENERGY_FORMULA,
                "ESTIMATED" if result["quality"] == "VALID" else "PARTIAL",
            ),
            "unit": "kWh",
            "temporalScope": "SITE_MAPPER_ACCUMULATED",
            "maxIntegratedGapSeconds": max_gap_seconds,
        }
    else:
        reported.pop("energyKwh", None)


def _canonicalize_breakers(conn, sample, max_gap_seconds):
    source_identity = _text(sample.get("sourceIdentity"))
    received_at = _timestamp(sample.get("receivedAt"))
    if not source_identity or received_at is None:
        raise ValueError("invalid canonical source")

    readings = sample.get("breakerReadings")
    if not isinstance(readings, list):
        return
    for reading in readings:
        if not isinstance(reading, dict):
            continue
        breaker_id = _text(reading.get("breakerId"))
        metrics = _record(reading.get("metrics"))
        if not breaker_id or metrics is None:
            continue
        voltage = _breaker_metric(metrics.get("voltageV"))
        current = _breaker_metric(metrics.get("currentA"))
        if voltage is None or current is None or voltage["observedAt"] != current["observedAt"]:
            metrics.pop("powerW", None)
            metrics.pop("energyKwh", None)
            continue
        reading_received = _timestamp(reading.get("receivedAt")) or received_at
        calibration_version = _text(current["raw"].get("calibrationVersion"))
        result = project_energy(
            conn,
            sample,
            breaker_id,
            source_identity,
            reading_received,
            voltage["observedAt"],
            voltage["value"],
            current["value"],
            calibration_version,
            max_gap_seconds,
            {
                "deviceId": _text(reading.get("deviceId")),
                "shelfId": _text(reading.get("shelfId")),
                "frameId": _text(reading.get("frameId")),
                "panelId": _text(reading.get("panelId")),
                "rawPointId": _text(reading.get("rawPointId")),
                "modbusPointId": _text(reading.get("modbusPointId")),
                "targetType": "EQUIPMENT",
            },
        )
        metrics["powerW"] = _derived_metric(
            result["powerW"],
            voltage["observedAt"],
            POWER_FORMULA,
            "ESTIMATED",
        )
        if result["energyLifetimeKwh"] is not None:
            metrics["energyKwh"] = _derived_metric(
                result["energyLifetimeKwh"],
                voltage["observedAt"],
                ENERGY_FORMULA,
                "ESTIMATED" if result["quality"] == "VALID" else "PARTIAL",
            )
        else:
            metrics.pop("energyKwh", None)


def _insert_breaker_rows(conn, sample):
    source_identity = _text(sample.get("sourceIdentity"))
    message_id = _text(sample.get("messageId"))
    received_at = _timestamp(sample.get("receivedAt"))
    if not source_identity or received_at is None:
        return 0
    rows = []
    for reading in sample.get("breakerReadings") or []:
        if not isinstance(reading, dict):
            continue
        metrics = _record(reading.get("metrics")) or {}
        observed_candidates = [
            _timestamp((_record(metrics.get(key)) or {}).get("observedAt"))
            for key in ("voltageV", "currentA", "powerW", "energyKwh")
        ]
        observed_at = next((value for value in observed_candidates if value is not None), None)
        if observed_at is None:
            continue
        current = _record(metrics.get("currentA")) or {}
        row = (
            observed_at,
            received_at,
            source_identity,
            _text(reading.get("deviceId")),
            _text(reading.get("shelfId")),
            _text(reading.get("frameId")),
            _text(reading.get("panelId")),
            _text(reading.get("breakerId")),
            _text(reading.get("rawPointId")),
            message_id,
            _text((_record(reading.get("state")) or {}).get("value")),
            _number((_record(metrics.get("voltageV")) or {}).get("value")),
            _number(current.get("value")),
            _number(current.get("rawValue")),
            _number(current.get("calibrationFactor")),
            _text(current.get("calibrationVersion")),
            _number((_record(metrics.get("powerW")) or {}).get("value")),
            _number((_record(metrics.get("energyKwh")) or {}).get("value")),
        )
        if not all(row[index] for index in (3, 4, 5, 6, 7, 8)):
            continue
        rows.append(row)
    if not rows:
        return 0
    with conn.cursor() as cur:
        cur.executemany(
            """
            INSERT INTO telemetry_samples (
              observed_at, received_at, source_identity, device_id, shelf_id,
              frame_id, panel_id, breaker_id, raw_point_id, message_id, state,
              voltage_v, current_a, raw_current_a, current_calibration_factor,
              current_calibration_version, power_w, energy_kwh
            ) VALUES (
              %s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s
            )
            ON CONFLICT DO NOTHING
            """,
            rows,
        )
    return len(rows)


def project_canonical_sample(dsn, payload):
    body = _record(payload)
    sample = _record(body.get("entitySample") if body else None)
    max_gap_seconds = _number(body.get("maxIntegrationGapSeconds") if body else None)
    if sample is None or max_gap_seconds is None or not (1 <= max_gap_seconds <= 86400):
        raise ValueError("invalid canonical projection envelope")
    if sample.get("protocol") != "BFDB":
        raise ValueError("canonical projection currently requires BFDB sample")

    canonical = json.loads(json.dumps(sample))
    with psycopg.connect(dsn) as conn:
        _canonicalize_breakers(conn, canonical, max_gap_seconds)
        _canonicalize_equipment_reported(conn, canonical, max_gap_seconds)
        inserted = _insert_breaker_rows(conn, canonical)

        target_id = _text(canonical.get("targetId"))
        target_type = canonical.get("targetType")
        source_identity = _text(canonical.get("sourceIdentity"))
        binding_id = _text(canonical.get("bindingId"))
        received_at = _timestamp(canonical.get("receivedAt"))
        if (
            not target_id
            or target_type not in ("DEVICE", "EQUIPMENT", "ACCESS_PORT")
            or not source_identity
            or not binding_id
            or received_at is None
            or not isinstance(canonical.get("reported"), dict)
        ):
            raise ValueError("invalid canonical entity sample")

        conn.execute(
            """
            INSERT INTO telemetry_entity_samples (
              target_id, target_type, source_identity, binding_id, received_at, sample
            ) VALUES (%s,%s,%s,%s,%s,%s)
            ON CONFLICT DO NOTHING
            """,
            (
                target_id,
                target_type,
                source_identity,
                binding_id,
                received_at,
                Jsonb(canonical),
            ),
        )
        canonical = upsert_current_state(conn, canonical)
        record_watermark(conn, received_at)
    return {"accepted": inserted + 1, "sample": canonical}


def query_current_samples(dsn, target_ids, target_type):
    if (
        not isinstance(target_ids, list)
        or not target_ids
        or len(target_ids) > 64
        or target_type not in ("DEVICE", "EQUIPMENT", "ACCESS_PORT")
    ):
        raise ValueError("invalid current-state query")
    with psycopg.connect(dsn) as conn:
        rows = conn.execute(
            """
            SELECT sample
            FROM telemetry_current_state
            WHERE target_type = %s
              AND target_id = ANY(%s)
            ORDER BY received_at ASC
            LIMIT 1000
            """,
            (target_type, target_ids),
        ).fetchall()
    return [row[0] for row in rows]
