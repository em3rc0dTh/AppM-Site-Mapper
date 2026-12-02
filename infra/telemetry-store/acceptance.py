import json
import os
import re
import uuid
from pathlib import Path

import psycopg
from psycopg.types.json import Jsonb

from lifecycle import audit_safety


GUARDIAN_VERSION = "p6-v1"
CONTRACT_PATH = Path(__file__).with_name("p11-gates.json")


class AcceptanceConflict(Exception):
    pass


def load_contract():
    return json.loads(CONTRACT_PATH.read_text(encoding="utf-8"))


def registry_map():
    contract = load_contract()
    return {item["gateId"]: item for item in contract["gates"]}


def _require_context(context):
    if not isinstance(context, dict):
        raise ValueError("applicability context must be an object")
    required = {
        "archivePolicy",
        "authorityFailoverEnabled",
        "meterResetEnabled",
        "rehydrationEnabled",
        "localArchiveStaging",
        "sourceCaptureRequired",
    }
    missing = sorted(required - set(context))
    if missing:
        raise ValueError("missing applicability context: " + ",".join(missing))
    if context["archivePolicy"] not in ("NONE", "OPTIONAL", "REQUIRED"):
        raise ValueError("invalid archivePolicy")
    for key in required - {"archivePolicy"}:
        if not isinstance(context[key], bool):
            raise ValueError(f"{key} must be boolean")
    return context


def gate_required(gate_id, context):
    context = _require_context(context)
    if gate_id == "E-14":
        return context["authorityFailoverEnabled"]
    if gate_id == "E-15":
        return context["meterResetEnabled"]

    if gate_id.startswith("A-"):
        number = int(gate_id.split("-")[1])
        policy = context["archivePolicy"]
        if number == 1:
            return policy == "NONE"
        if number == 2:
            return policy == "OPTIONAL"
        if number in (3, 4, 5, 6, 7, 8, 9, 10, 15):
            return policy == "REQUIRED"
        if number == 11:
            return context["rehydrationEnabled"]
        if number == 12:
            return policy != "NONE"
        if number == 13:
            return context["localArchiveStaging"]
        if number == 14:
            return context["sourceCaptureRequired"]
        return False

    return True


def _sync_registry(conn):
    contract = load_contract()
    for gate in contract["gates"]:
        conn.execute(
            """
            INSERT INTO telemetry_acceptance_gate_registry (
              gate_id, gate_name, expected_result, severity,
              severity_contract, contract_version, updated_at
            ) VALUES (%s,%s,%s,%s,%s,%s,NOW())
            ON CONFLICT (gate_id)
            DO UPDATE SET
              gate_name=EXCLUDED.gate_name,
              expected_result=EXCLUDED.expected_result,
              severity=EXCLUDED.severity,
              severity_contract=EXCLUDED.severity_contract,
              contract_version=EXCLUDED.contract_version,
              updated_at=NOW()
            """,
            (
                gate["gateId"],
                gate["gate"],
                gate["expected"],
                gate["severity"],
                gate["severityContract"],
                contract["planBlobSha"],
            ),
        )
    return contract


def start_run(
    dsn,
    release_sha,
    environment_id,
    storage_domain,
    schema_version,
    capacity_profile_id,
    modbus_contract_version,
    modbus_contract_sha256,
    config_hashes,
    applicability_context,
    operator_identity,
):
    if not all(
        isinstance(value, str) and value.strip()
        for value in (
            release_sha,
            environment_id,
            storage_domain,
            schema_version,
            modbus_contract_version,
            modbus_contract_sha256,
            operator_identity,
        )
    ):
        raise ValueError("acceptance run identity fields are required")
    if not re.fullmatch(r"[0-9a-fA-F]{64}", modbus_contract_sha256):
        raise ValueError("modbus_contract_sha256 must be a SHA-256 hex digest")
    if not isinstance(config_hashes, dict) or not config_hashes:
        raise ValueError("config_hashes evidence is required")
    context = _require_context(applicability_context)
    run_id = uuid.uuid4()

    with psycopg.connect(dsn) as conn:
        profile = conn.execute(
            """
            SELECT storage_domain
            FROM telemetry_capacity_profiles
            WHERE capacity_profile_id=%s
            """,
            (capacity_profile_id,),
        ).fetchone()
        if not profile:
            raise ValueError("capacity profile not found")
        if profile[0] != storage_domain:
            raise ValueError("capacity profile belongs to another storage domain")

        contract = _sync_registry(conn)
        postgres_version = conn.execute("SHOW server_version").fetchone()[0]
        timescale_version = conn.execute(
            "SELECT extversion FROM pg_extension WHERE extname='timescaledb'"
        ).fetchone()[0]

        conn.execute(
            """
            INSERT INTO telemetry_acceptance_runs (
              acceptance_run_id, release_sha, environment_id, storage_domain,
              schema_version, postgres_version, timescale_version,
              guardian_version, capacity_profile_id,
              modbus_contract_version, modbus_contract_sha256,
              config_hashes, applicability_context, gate_contract,
              status, certification_state, operator_identity
            ) VALUES (
              %s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,
              'RUNNING','NOT_READY',%s
            )
            """,
            (
                run_id,
                release_sha.strip(),
                environment_id.strip(),
                storage_domain.strip(),
                schema_version.strip(),
                postgres_version,
                timescale_version,
                GUARDIAN_VERSION,
                capacity_profile_id,
                modbus_contract_version.strip(),
                modbus_contract_sha256.lower(),
                Jsonb(config_hashes),
                Jsonb(context),
                Jsonb(contract),
                operator_identity.strip(),
            ),
        )
    return {
        "acceptanceRunId": str(run_id),
        "status": "RUNNING",
        "certificationState": "NOT_READY",
        "gateContractSha": contract["planBlobSha"],
        "gateCount": len(contract["gates"]),
    }


def _run(conn, run_id, lock=False):
    suffix = " FOR UPDATE" if lock else ""
    row = conn.execute(
        f"""
        SELECT acceptance_run_id, release_sha, environment_id, storage_domain,
          capacity_profile_id, modbus_contract_version, modbus_contract_sha256,
          config_hashes, applicability_context, gate_contract,
          status, certification_state, operator_identity,
          timescale_version, postgres_version
        FROM telemetry_acceptance_runs
        WHERE acceptance_run_id=%s{suffix}
        """,
        (run_id,),
    ).fetchone()
    if not row:
        raise ValueError("acceptance run not found")
    return {
        "acceptanceRunId": str(row[0]),
        "releaseSha": row[1],
        "environmentId": row[2],
        "storageDomain": row[3],
        "capacityProfileId": row[4],
        "modbusContractVersion": row[5],
        "modbusContractSha256": row[6],
        "configHashes": row[7] or {},
        "applicabilityContext": row[8] or {},
        "gateContract": row[9] or {},
        "status": row[10],
        "certificationState": row[11],
        "operatorIdentity": row[12],
        "timescaleVersion": row[13],
        "postgresVersion": row[14],
    }


def record_gate(
    dsn,
    run_id,
    gate_id,
    result,
    evidence,
    owner,
    tolerance=None,
    applicability=None,
):
    if result not in ("PASS", "FAIL", "BLOCKED", "NOT_APPLICABLE"):
        raise ValueError("invalid gate result")
    if not isinstance(evidence, dict):
        raise ValueError("gate evidence must be an object")
    if not owner:
        raise ValueError("gate owner is required")

    registry = registry_map()
    gate = registry.get(gate_id)
    if not gate:
        raise ValueError("unknown P11 gate")

    with psycopg.connect(dsn) as conn:
        run = _run(conn, run_id, lock=True)
        if run["status"] != "RUNNING":
            raise AcceptanceConflict("ACCEPTANCE_RUN_NOT_RUNNING")
        required = gate_required(gate_id, run["applicabilityContext"])
        if result == "NOT_APPLICABLE":
            if required:
                raise AcceptanceConflict("REQUIRED_GATE_CANNOT_BE_NOT_APPLICABLE")
            if not evidence.get("rationale"):
                raise ValueError("NOT_APPLICABLE requires evidence.rationale")
        if result == "PASS" and not evidence:
            raise ValueError("PASS requires objective evidence")

        conn.execute(
            """
            INSERT INTO telemetry_acceptance_gate_results (
              acceptance_run_id, gate_id, severity, result,
              applicability, evidence, tolerance, owner, executed_at
            ) VALUES (%s,%s,%s,%s,%s,%s,%s,%s,NOW())
            ON CONFLICT (acceptance_run_id, gate_id)
            DO UPDATE SET
              severity=EXCLUDED.severity,
              result=EXCLUDED.result,
              applicability=EXCLUDED.applicability,
              evidence=EXCLUDED.evidence,
              tolerance=EXCLUDED.tolerance,
              owner=EXCLUDED.owner,
              executed_at=NOW()
            """,
            (
                run_id,
                gate_id,
                gate["severity"],
                result,
                Jsonb(
                    {
                        "required": required,
                        **(applicability or {}),
                    }
                ),
                Jsonb(evidence),
                Jsonb(tolerance or {}),
                owner,
            ),
        )

    return {
        "acceptanceRunId": str(run_id),
        "gateId": gate_id,
        "result": result,
        "required": required,
    }


def add_artifact(dsn, run_id, artifact_type, artifact_ref, sha256=None, metadata=None):
    if not artifact_type or not artifact_ref:
        raise ValueError("artifact_type and artifact_ref are required")
    if sha256 is not None and not re.fullmatch(r"[0-9a-fA-F]{64}", sha256):
        raise ValueError("artifact sha256 invalid")
    with psycopg.connect(dsn) as conn:
        run = _run(conn, run_id)
        if run["status"] not in ("RUNNING", "PASSED"):
            raise AcceptanceConflict("ACCEPTANCE_RUN_CLOSED")
        conn.execute(
            """
            INSERT INTO telemetry_acceptance_artifacts (
              acceptance_run_id, artifact_type, artifact_ref, sha256, metadata
            ) VALUES (%s,%s,%s,%s,%s)
            ON CONFLICT (acceptance_run_id, artifact_type, artifact_ref)
            DO UPDATE SET sha256=EXCLUDED.sha256,
              metadata=EXCLUDED.metadata
            """,
            (
                run_id,
                artifact_type,
                artifact_ref,
                sha256.lower() if sha256 else None,
                Jsonb(metadata or {}),
            ),
        )


def _deployment_archive_policy(conn):
    rows = conn.execute(
        """
        SELECT archive_policy
        FROM telemetry_retention_policy
        WHERE enabled=TRUE
          AND retention_class IN ('RAW_RETIRABLE','RAW_ARCHIVE_REQUIRED')
        """
    ).fetchall()
    values = {row[0] for row in rows}
    if "REQUIRED" in values:
        return "REQUIRED"
    if "OPTIONAL" in values:
        return "OPTIONAL"
    return "NONE"


def _hard_state_checks(conn, run):
    failures = []
    profile = conn.execute(
        """
        SELECT storage_domain, status
        FROM telemetry_capacity_profiles
        WHERE capacity_profile_id=%s
        """,
        (run["capacityProfileId"],),
    ).fetchone()
    if not profile or profile[1] != "APPROVED":
        failures.append("P10_CAPACITY_PROFILE_NOT_APPROVED")
    elif profile[0] != run["storageDomain"]:
        failures.append("P10_CAPACITY_PROFILE_DOMAIN_MISMATCH")

    extension = conn.execute(
        "SELECT extversion FROM pg_extension WHERE extname='timescaledb'"
    ).fetchone()
    if not extension or extension[0] != run["timescaleVersion"]:
        failures.append("TIMESCALE_VERSION_CHANGED_DURING_ACCEPTANCE")

    if run["modbusContractVersion"] != "1.3":
        failures.append("MODBUS_CONTRACT_VERSION_NOT_1_3")
    if not re.fullmatch(r"[0-9a-f]{64}", run["modbusContractSha256"]):
        failures.append("MODBUS_CONTRACT_HASH_INVALID")

    if _deployment_archive_policy(conn) != run["applicabilityContext"]["archivePolicy"]:
        failures.append("ARCHIVE_POLICY_CONTEXT_DRIFT")

    migration = conn.execute(
        """
        SELECT mode, status
        FROM telemetry_migration_runs
        ORDER BY started_at DESC
        LIMIT 1
        """
    ).fetchone()
    if not migration or migration[0] != "RETENTION_ELIGIBLE" or migration[1] not in (
        "RUNNING",
        "COMPLETED",
    ):
        failures.append("P5_NOT_RETENTION_ELIGIBLE")

    if conn.execute(
        "SELECT count(*) FROM telemetry_reconciliation_log WHERE status='OPEN'"
    ).fetchone()[0]:
        failures.append("OPEN_RECONCILIATION")

    return failures


def _results(conn, run_id):
    rows = conn.execute(
        """
        SELECT gate_id, result, evidence
        FROM telemetry_acceptance_gate_results
        WHERE acceptance_run_id=%s
        """,
        (run_id,),
    ).fetchall()
    return {row[0]: {"result": row[1], "evidence": row[2] or {}} for row in rows}


def finalize_run(dsn, run_id):
    with psycopg.connect(dsn) as conn:
        run = _run(conn, run_id, lock=True)
        if run["status"] != "RUNNING":
            raise AcceptanceConflict("ACCEPTANCE_RUN_NOT_RUNNING")

        safety = audit_safety(dsn, run["storageDomain"])
        results = _results(conn, run_id)
        contract = run["gateContract"]
        required = []
        missing = []
        failed = []
        blocked = []
        for gate in contract.get("gates", []):
            gate_id = gate["gateId"]
            if not gate_required(gate_id, run["applicabilityContext"]):
                continue
            required.append(gate_id)
            value = results.get(gate_id)
            if not value:
                missing.append(gate_id)
            elif value["result"] == "FAIL":
                failed.append(gate_id)
            elif value["result"] != "PASS":
                blocked.append(gate_id)

        hard_failures = _hard_state_checks(conn, run)
        if safety["status"] != "HEALTHY":
            hard_failures.append("P8_LIFECYCLE_SAFETY_NOT_HEALTHY")

        if failed or hard_failures:
            status = "FAILED"
            certification = "NOT_READY"
        elif missing or blocked:
            status = "BLOCKED"
            certification = "NOT_READY"
        else:
            status = "PASSED"
            certification = "ACTIVE_RETENTION_CERTIFIED"

        conn.execute(
            """
            UPDATE telemetry_acceptance_runs
            SET status=%s, certification_state=%s,
              completed_at=NOW(), updated_at=NOW()
            WHERE acceptance_run_id=%s
            """,
            (status, certification, run_id),
        )

    return {
        "acceptanceRunId": str(run_id),
        "status": status,
        "certificationState": certification,
        "requiredGateCount": len(required),
        "missingGates": missing,
        "failedGates": failed,
        "blockedGates": blocked,
        "hardFailures": hard_failures,
    }


def _prefix_pass(results, contract, context, prefix):
    for gate in contract.get("gates", []):
        gate_id = gate["gateId"]
        if not gate_id.startswith(prefix):
            continue
        if not gate_required(gate_id, context):
            continue
        if results.get(gate_id, {}).get("result") != "PASS":
            return False
    return True


def authorize_guardian(
    dsn,
    run_id,
    dataset_allowlist,
    authorized_by,
    authorization_ref,
):
    if not isinstance(dataset_allowlist, list) or not dataset_allowlist:
        raise ValueError("dataset_allowlist must be a non-empty list")
    if len(set(dataset_allowlist)) != len(dataset_allowlist):
        raise ValueError("dataset_allowlist contains duplicates")
    if not authorized_by or not authorization_ref:
        raise ValueError("explicit authorization identity/ref required")

    with psycopg.connect(dsn) as conn:
        run = _run(conn, run_id, lock=True)
        if (
            run["status"] != "PASSED"
            or run["certificationState"] != "ACTIVE_RETENTION_CERTIFIED"
        ):
            raise AcceptanceConflict("ACCEPTANCE_RUN_NOT_ACTIVE_CERTIFIED")

        profile = conn.execute(
            """
            SELECT status
            FROM telemetry_capacity_profiles
            WHERE capacity_profile_id=%s
            """,
            (run["capacityProfileId"],),
        ).fetchone()
        if not profile or profile[0] != "APPROVED":
            raise AcceptanceConflict("CAPACITY_PROFILE_NO_LONGER_APPROVED")

        safety = audit_safety(dsn, run["storageDomain"])
        if safety["status"] != "HEALTHY":
            raise AcceptanceConflict("LIFECYCLE_SAFETY_NO_LONGER_HEALTHY")

        for dataset in dataset_allowlist:
            policy = conn.execute(
                """
                SELECT retention_class, enabled
                FROM telemetry_retention_policy
                WHERE dataset=%s
                """,
                (dataset,),
            ).fetchone()
            if (
                not policy
                or not policy[1]
                or policy[0] not in ("RAW_RETIRABLE", "RAW_ARCHIVE_REQUIRED")
            ):
                raise AcceptanceConflict(
                    f"DATASET_NOT_EXPLICITLY_RETIRABLE:{dataset}"
                )
            ready = conn.execute(
                """
                SELECT 1
                FROM telemetry_lifecycle_ranges
                WHERE dataset=%s AND state='RAW_RETIREMENT_READY'
                LIMIT 1
                """,
                (dataset,),
            ).fetchone()
            if not ready:
                raise AcceptanceConflict(
                    f"NO_RETIREMENT_READY_RANGE:{dataset}"
                )

        existing = conn.execute(
            """
            SELECT authorization_id
            FROM telemetry_guardian_authorizations
            WHERE storage_domain=%s AND active=TRUE
            FOR UPDATE
            """,
            (run["storageDomain"],),
        ).fetchone()
        if existing:
            raise AcceptanceConflict(
                "ACTIVE_GUARDIAN_AUTHORIZATION_ALREADY_EXISTS"
            )

        results = _results(conn, run_id)
        contract = run["gateContract"]
        context = run["applicabilityContext"]
        evidence = {
            "acceptanceRunId": str(run_id),
            "authorizationRef": authorization_ref,
            "p1Certified": _prefix_pass(results, contract, context, "E-"),
            "p2Certified": _prefix_pass(results, contract, context, "C-"),
            "p3Certified": _prefix_pass(results, contract, context, "R-"),
            "p4Certified": _prefix_pass(results, contract, context, "Q-"),
            "p5Certified": _prefix_pass(results, contract, context, "M-"),
            "p6Certified": _prefix_pass(results, contract, context, "G-"),
            "p7ArchiveCertified": _prefix_pass(results, contract, context, "A-"),
            "p8LifecycleCertified": _prefix_pass(results, contract, context, "T-"),
            "p9WireCertified": _prefix_pass(results, contract, context, "B-"),
            "p10CapacityCertified": _prefix_pass(results, contract, context, "K-"),
            "qdfContractsCertified": _prefix_pass(results, contract, context, "B-"),
            "goldenPathCertified": results.get("X-01", {}).get("result") == "PASS",
            "uiHierarchyCertified": results.get("X-02", {}).get("result") == "PASS",
            "failureInjectionCertified": results.get("X-03", {}).get("result") == "PASS",
            "p11Passed": True,
            "exactRangeRefreshExclusion": False,
        }
        if not all(
            value is True
            for key, value in evidence.items()
            if key.endswith("Certified") or key == "p11Passed"
        ):
            raise AcceptanceConflict("CERTIFICATION_EVIDENCE_INCOMPLETE")

        authorization_id = uuid.uuid4()
        conn.execute(
            """
            INSERT INTO telemetry_guardian_authorizations (
              authorization_id, storage_domain, acceptance_run_id,
              capacity_profile_id, dataset_allowlist, evidence,
              active, authorized_by
            ) VALUES (%s,%s,%s,%s,%s,%s,TRUE,%s)
            """,
            (
                authorization_id,
                run["storageDomain"],
                str(run_id),
                run["capacityProfileId"],
                Jsonb(dataset_allowlist),
                Jsonb(evidence),
                authorized_by,
            ),
        )

    return {
        "authorizationId": str(authorization_id),
        "storageDomain": run["storageDomain"],
        "datasetAllowlist": dataset_allowlist,
        "active": True,
        "authorizedBy": authorized_by,
        "authorizationRef": authorization_ref,
    }


def revoke_authorization(dsn, authorization_id, actor, reason):
    if not actor or not reason:
        raise ValueError("actor and reason are required")
    with psycopg.connect(dsn) as conn:
        row = conn.execute(
            """
            SELECT active
            FROM telemetry_guardian_authorizations
            WHERE authorization_id=%s
            FOR UPDATE
            """,
            (authorization_id,),
        ).fetchone()
        if not row:
            raise ValueError("authorization not found")
        if not row[0]:
            return {"authorizationId": str(authorization_id), "active": False}
        conn.execute(
            """
            UPDATE telemetry_guardian_authorizations
            SET active=FALSE, revoked_at=NOW(),
              evidence=evidence || %s
            WHERE authorization_id=%s
            """,
            (
                Jsonb(
                    {
                        "revokedBy": actor,
                        "revokedReason": reason,
                    }
                ),
                authorization_id,
            ),
        )
    return {"authorizationId": str(authorization_id), "active": False}
