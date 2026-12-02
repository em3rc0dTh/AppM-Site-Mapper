import argparse
import json
import os
import uuid
from datetime import datetime, timezone

import psycopg
from psycopg.types.json import Jsonb


def utcnow():
    return datetime.now(timezone.utc)


def snapshot(conn, storage_domain):
    runtime = conn.execute(
        """
        SELECT requested_mode, effective_mode, pressure_state,
          manual_pause, paused_reason, last_error, updated_at
        FROM telemetry_guardian_runtime_state
        WHERE storage_domain=%s
        """,
        (storage_domain,),
    ).fetchone()
    policies = conn.execute(
        """
        SELECT dataset, retention_class, archive_policy, enabled
        FROM telemetry_retention_policy
        ORDER BY dataset
        """
    ).fetchall()
    holds = conn.execute(
        """
        SELECT hold_id, dataset, range_start, range_end, reason, actor
        FROM telemetry_retention_holds
        WHERE active=TRUE
        ORDER BY created_at
        """
    ).fetchall()
    return {
        "runtime": None if not runtime else {
            "requestedMode": runtime[0],
            "effectiveMode": runtime[1],
            "pressureState": runtime[2],
            "manualPause": bool(runtime[3]),
            "pausedReason": runtime[4],
            "lastError": runtime[5],
            "updatedAt": runtime[6].isoformat() if runtime[6] else None,
        },
        "policies": [
            {
                "dataset": row[0],
                "retentionClass": row[1],
                "archivePolicy": row[2],
                "enabled": bool(row[3]),
            }
            for row in policies
        ],
        "holds": [
            {
                "holdId": str(row[0]),
                "dataset": row[1],
                "from": row[2].isoformat() if row[2] else None,
                "to": row[3].isoformat() if row[3] else None,
                "reason": row[4],
                "actor": row[5],
            }
            for row in holds
        ],
    }


def audit(conn, storage_domain, action, actor, reason, before, after):
    conn.execute(
        """
        INSERT INTO telemetry_guardian_admin_events (
          admin_event_id, storage_domain, action, actor, reason,
          before_state, after_state
        ) VALUES (%s,%s,%s,%s,%s,%s,%s)
        """,
        (
            uuid.uuid4(),
            storage_domain,
            action,
            actor,
            reason,
            Jsonb(before),
            Jsonb(after),
        ),
    )


def require_identity(args):
    if not args.actor or not args.reason:
        raise ValueError("--actor and --reason are required")


def pause(conn, storage_domain, actor, reason):
    before = snapshot(conn, storage_domain)
    conn.execute(
        """
        INSERT INTO telemetry_guardian_runtime_state (
          storage_domain, requested_mode, effective_mode, pressure_state,
          manual_pause, manual_pause_actor, manual_pause_at,
          paused_reason, updated_at
        ) VALUES (
          %s,'OBSERVE','OBSERVE','PAUSED',TRUE,%s,NOW(),%s,NOW()
        )
        ON CONFLICT (storage_domain)
        DO UPDATE SET
          manual_pause=TRUE,
          manual_pause_actor=EXCLUDED.manual_pause_actor,
          manual_pause_at=NOW(),
          effective_mode='OBSERVE',
          pressure_state='PAUSED',
          paused_reason=EXCLUDED.paused_reason,
          updated_at=NOW()
        """,
        (storage_domain, actor, reason),
    )
    after = snapshot(conn, storage_domain)
    audit(conn, storage_domain, "PAUSE", actor, reason, before, after)
    return after


def resume(conn, storage_domain, actor, reason):
    before = snapshot(conn, storage_domain)
    row = conn.execute(
        """
        SELECT manual_pause
        FROM telemetry_guardian_runtime_state
        WHERE storage_domain=%s
        FOR UPDATE
        """,
        (storage_domain,),
    ).fetchone()
    if not row:
        raise ValueError("Guardian runtime state does not exist")
    conn.execute(
        """
        UPDATE telemetry_guardian_runtime_state
        SET manual_pause=FALSE,
          manual_pause_actor=NULL,
          manual_pause_at=NULL,
          paused_reason=NULL,
          effective_mode='OBSERVE',
          pressure_state='UNCONFIGURED',
          updated_at=NOW()
        WHERE storage_domain=%s
        """,
        (storage_domain,),
    )
    after = snapshot(conn, storage_domain)
    audit(conn, storage_domain, "RESUME", actor, reason, before, after)
    return after


def set_policy(conn, storage_domain, dataset, retention_class, archive_policy, enabled, actor, reason):
    allowed_classes = {
        "RAW_RETIRABLE",
        "RAW_ARCHIVE_REQUIRED",
        "PERMANENT",
        "PROTECTED_NO_POLICY",
    }
    if retention_class not in allowed_classes:
        raise ValueError("invalid retention class")
    if archive_policy not in ("NONE", "OPTIONAL", "REQUIRED"):
        raise ValueError("invalid archive policy")
    if dataset == "industrial_observations" and retention_class != "PROTECTED_NO_POLICY":
        raise ValueError("industrial_observations is protected by the frozen contract")
    if dataset == "telemetry_entity_samples" and retention_class != "PROTECTED_NO_POLICY":
        raise ValueError(
            "telemetry_entity_samples remains protected in v1 until its generic entity-history semantics have a certified permanent replacement"
        )
    if retention_class in ("PERMANENT", "PROTECTED_NO_POLICY") and enabled:
        raise ValueError("non-retirable datasets cannot be enabled for retirement")
    if retention_class == "RAW_ARCHIVE_REQUIRED" and archive_policy != "REQUIRED":
        raise ValueError("RAW_ARCHIVE_REQUIRED requires archivePolicy REQUIRED")

    before = snapshot(conn, storage_domain)
    conn.execute(
        """
        INSERT INTO telemetry_retention_policy (
          dataset, retention_class, archive_policy, enabled,
          updated_at, updated_by
        ) VALUES (%s,%s,%s,%s,NOW(),%s)
        ON CONFLICT (dataset)
        DO UPDATE SET
          retention_class=EXCLUDED.retention_class,
          archive_policy=EXCLUDED.archive_policy,
          enabled=EXCLUDED.enabled,
          updated_at=NOW(),
          updated_by=EXCLUDED.updated_by
        """,
        (dataset, retention_class, archive_policy, enabled, actor),
    )
    after = snapshot(conn, storage_domain)
    audit(conn, storage_domain, "SET_POLICY", actor, reason, before, after)
    return after


def add_hold(conn, storage_domain, dataset, start, end, actor, reason):
    if (start is None) != (end is None):
        raise ValueError("hold range requires both --from and --to")
    if start is not None and end <= start:
        raise ValueError("invalid hold range")
    before = snapshot(conn, storage_domain)
    hold_id = uuid.uuid4()
    conn.execute(
        """
        INSERT INTO telemetry_retention_holds (
          hold_id, dataset, range_start, range_end, active,
          reason, actor
        ) VALUES (%s,%s,%s,%s,TRUE,%s,%s)
        """,
        (hold_id, dataset, start, end, reason, actor),
    )
    after = snapshot(conn, storage_domain)
    audit(conn, storage_domain, "ADD_HOLD", actor, reason, before, after)
    return {"holdId": str(hold_id), **after}


def release_hold(conn, storage_domain, hold_id, actor, reason):
    before = snapshot(conn, storage_domain)
    row = conn.execute(
        """
        SELECT active
        FROM telemetry_retention_holds
        WHERE hold_id=%s
        FOR UPDATE
        """,
        (hold_id,),
    ).fetchone()
    if not row:
        raise ValueError("hold not found")
    conn.execute(
        """
        UPDATE telemetry_retention_holds
        SET active=FALSE, released_at=NOW()
        WHERE hold_id=%s
        """,
        (hold_id,),
    )
    after = snapshot(conn, storage_domain)
    audit(conn, storage_domain, "RELEASE_HOLD", actor, reason, before, after)
    return after


def parse_time(value):
    if value is None:
        return None
    parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if parsed.tzinfo is None:
        raise ValueError("timestamp must be timezone-aware")
    return parsed.astimezone(timezone.utc)


def parser():
    root=argparse.ArgumentParser()
    root.add_argument(
        "--storage-domain",
        default=os.getenv("GUARDIAN_STORAGE_DOMAIN", "timescale-primary"),
    )
    sub=root.add_subparsers(dest="command", required=True)

    sub.add_parser("status")

    for name in ("pause","resume"):
        cmd=sub.add_parser(name)
        cmd.add_argument("--actor", required=True)
        cmd.add_argument("--reason", required=True)

    policy=sub.add_parser("set-policy")
    policy.add_argument("--dataset", required=True)
    policy.add_argument("--retention-class", required=True)
    policy.add_argument("--archive-policy", required=True)
    policy.add_argument("--enabled", choices=("true","false"), required=True)
    policy.add_argument("--actor", required=True)
    policy.add_argument("--reason", required=True)

    hold=sub.add_parser("hold")
    hold.add_argument("--dataset")
    hold.add_argument("--from", dest="from_time")
    hold.add_argument("--to", dest="to_time")
    hold.add_argument("--actor", required=True)
    hold.add_argument("--reason", required=True)

    release=sub.add_parser("release-hold")
    release.add_argument("--hold-id", required=True)
    release.add_argument("--actor", required=True)
    release.add_argument("--reason", required=True)

    return root


def main():
    args=parser().parse_args()
    dsn=os.environ["TIMESCALE_DSN"]
    domain=args.storage_domain.strip()
    with psycopg.connect(dsn) as conn:
        if args.command=="status":
            result=snapshot(conn, domain)
        elif args.command=="pause":
            result=pause(conn,domain,args.actor,args.reason)
        elif args.command=="resume":
            result=resume(conn,domain,args.actor,args.reason)
        elif args.command=="set-policy":
            result=set_policy(
                conn,domain,args.dataset,args.retention_class,args.archive_policy,
                args.enabled=="true",args.actor,args.reason
            )
        elif args.command=="hold":
            result=add_hold(
                conn,domain,args.dataset,parse_time(args.from_time),
                parse_time(args.to_time),args.actor,args.reason
            )
        else:
            result=release_hold(
                conn,domain,uuid.UUID(args.hold_id),args.actor,args.reason
            )
    print(json.dumps(result,sort_keys=True,default=str))


if __name__=="__main__":
    main()
