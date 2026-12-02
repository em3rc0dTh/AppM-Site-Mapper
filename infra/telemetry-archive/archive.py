import argparse
import hashlib
import json
import os
import shutil
import sys
import uuid
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

import pyarrow as pa
import pyarrow.parquet as pq
import psycopg
from psycopg.types.json import Jsonb
from pymongo import MongoClient


UTC = timezone.utc
ARCHIVE_VERSION = "p7-v1"
PARQUET_COMPRESSION = "zstd"


class ArchiveError(Exception):
    state = "FAILED_EXPORT"


class ArchiveBackendError(ArchiveError):
    state = "FAILED_BACKEND"


class ArchiveChecksumError(ArchiveError):
    state = "FAILED_CHECKSUM"


class ArchiveReadbackError(ArchiveError):
    state = "FAILED_READBACK"


class ArchiveRowCountError(ArchiveError):
    state = "FAILED_ROWCOUNT"


class ArchiveSchemaError(ArchiveError):
    state = "FAILED_SCHEMA"


def utcnow():
    return datetime.now(UTC)


def parse_time(value):
    parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if parsed.tzinfo is None:
        raise ValueError("timestamp must be timezone-aware")
    return parsed.astimezone(UTC)


def iso_z(value):
    return value.astimezone(UTC).isoformat().replace("+00:00", "Z")


def canonical_json(value):
    def default(item):
        if isinstance(item, datetime):
            return iso_z(item)
        return str(item)
    return json.dumps(
        value,
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
        default=default,
    )


def sha256_bytes(data):
    return hashlib.sha256(data).hexdigest()


def sha256_file(path):
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        while True:
            block = handle.read(1024 * 1024)
            if not block:
                break
            digest.update(block)
    return digest.hexdigest()


@dataclass
class FilesystemBackend:
    root: Path
    identity: str

    @classmethod
    def from_environment(cls):
        root = Path(os.environ["ARCHIVE_ROOT"]).resolve()
        root.mkdir(parents=True, exist_ok=True)
        return cls(root=root, identity=f"filesystem:{root}")

    def assert_required_separation(self):
        operational = os.getenv("OPERATIONAL_STORAGE_PATH", "").strip()
        if not operational:
            raise ArchiveBackendError(
                "REQUIRED archive needs OPERATIONAL_STORAGE_PATH to prove physical separation"
            )
        operational_path = Path(operational).resolve()
        if not operational_path.exists():
            raise ArchiveBackendError("operational storage path is unavailable")
        if os.stat(self.root).st_dev == os.stat(operational_path).st_dev:
            raise ArchiveBackendError(
                "REQUIRED archive target shares the operational storage device"
            )

    def archive_dir(self, dataset, archive_id, start):
        return (
            self.root
            / "site-mapper"
            / "telemetry"
            / f"archive-version={ARCHIVE_VERSION}"
            / f"dataset={dataset}"
            / f"year={start.year:04d}"
            / f"month={start.month:02d}"
            / f"cohort={archive_id}"
        )

    def read_bytes(self, path):
        with open(path, "rb") as handle:
            return handle.read()


def range_union_covers(rows, start, end):
    cursor = start
    for left, right in sorted(rows, key=lambda item: item[0]):
        if right <= cursor:
            continue
        if left > cursor:
            return False
        cursor = max(cursor, right)
        if cursor >= end:
            return True
    return False


def frozen_evidence(conn, start, end):
    p5 = conn.execute(
        """
        SELECT migration_run_id, range_start, range_end, state
        FROM telemetry_migration_ranges
        WHERE dataset = 'telemetry_hourly'
          AND state = 'FROZEN'
          AND range_start < %s AND range_end > %s
        ORDER BY range_start
        """,
        (end, start),
    ).fetchall()
    p5_ranges = [(row[1], row[2]) for row in p5]
    if not range_union_covers(p5_ranges, start, end):
        raise ArchiveError("P5 range is not fully FROZEN")

    p3 = conn.execute(
        """
        SELECT range_start, range_end, revision
        FROM telemetry_history_coverage
        WHERE dataset = 'telemetry'
          AND resolution = 'HOURLY'
          AND lifecycle = 'FROZEN'
          AND range_start < %s AND range_end > %s
        ORDER BY range_start
        """,
        (end, start),
    ).fetchall()
    p3_ranges = [(row[0], row[1]) for row in p3]
    if not range_union_covers(p3_ranges, start, end):
        raise ArchiveError("P3 HOURLY coverage is not fully FROZEN")

    return (
        [
            {
                "migrationRunId": str(row[0]),
                "from": row[1].isoformat(),
                "to": row[2].isoformat(),
                "state": row[3],
            }
            for row in p5
        ],
        [
            {
                "from": row[0].isoformat(),
                "to": row[1].isoformat(),
                "revision": int(row[2]),
                "lifecycle": "FROZEN",
            }
            for row in p3
        ],
    )


def source_chunks(conn, dataset, start, end):
    rows = conn.execute(
        """
        SELECT chunk_schema, chunk_name, range_start, range_end,
          pg_total_relation_size(
            (quote_ident(chunk_schema) || '.' || quote_ident(chunk_name))::regclass
          )
        FROM timescaledb_information.chunks
        WHERE hypertable_schema = 'public'
          AND hypertable_name = %s
          AND range_start < %s
          AND range_end > %s
        ORDER BY range_start, chunk_name
        """,
        (dataset, end, start),
    ).fetchall()
    refs = []
    for schema, name, left, right, size in rows:
        if left < start or right > end:
            raise ArchiveError(
                f"archive range cuts physical chunk {schema}.{name}; align the cohort"
            )
        refs.append(
            {
                "schema": schema,
                "name": name,
                "from": left.isoformat(),
                "to": right.isoformat(),
                "bytes": int(size or 0),
            }
        )
    if not refs:
        raise ArchiveError("no Timescale chunks exist for archive range")
    return refs


def source_capture_ttl_evidence(conn, start, end, required):
    if not required:
        return {}
    row = conn.execute(
        """
        SELECT source_inventory
        FROM telemetry_migration_runs
        WHERE mode = 'RETENTION_ELIGIBLE'
          AND status IN ('RUNNING','COMPLETED')
        ORDER BY started_at DESC
        LIMIT 1
        """
    ).fetchone()
    if not row:
        raise ArchiveError("SOURCE_CAPTURE_REQUIRED needs a certified P5 migration run")
    inventory = row[0] or {}
    capture = inventory.get("sourceCapture") if isinstance(inventory, dict) else None
    if not isinstance(capture, dict):
        raise ArchiveError("SOURCE_CAPTURE TTL evidence is missing from P5 inventory")
    expiry = capture.get("earliestExpiresAt")
    if not expiry:
        raise ArchiveError("SOURCE_CAPTURE earliest expiry is unknown")
    if parse_time(expiry) <= utcnow():
        raise ArchiveError("SOURCE_CAPTURE TTL has already reached earliest inventoried expiry")
    return capture


def create_catalog(
    conn,
    archive_id,
    dataset,
    source_class,
    start,
    end,
    policy,
    backend,
    chunks,
    p5_refs,
    p3_refs,
):
    conn.execute(
        """
        INSERT INTO telemetry_archive_catalog (
          archive_id, archive_version, dataset, source_class,
          range_start, range_end, policy, backend_type, backend_identity,
          state, source_chunks, p5_migration_refs, p3_rollup_refs
        ) VALUES (
          %s,%s,%s,%s,%s,%s,%s,'FILESYSTEM',%s,'PLANNED',%s,%s,%s
        )
        """,
        (
            archive_id,
            ARCHIVE_VERSION,
            dataset,
            source_class,
            start,
            end,
            policy,
            backend.identity,
            Jsonb(chunks),
            Jsonb(p5_refs),
            Jsonb(p3_refs),
        ),
    )


def set_state(conn, archive_id, state, verification=None):
    conn.execute(
        """
        UPDATE telemetry_archive_catalog
        SET state=%s,
          verification=COALESCE(%s, verification),
          updated_at=NOW(),
          verified_at=CASE WHEN %s='VERIFIED' THEN NOW() ELSE verified_at END,
          committed_at=CASE WHEN %s='COMMITTED' THEN NOW() ELSE committed_at END,
          last_verification_at=CASE
            WHEN %s IN ('VERIFIED','COMMITTED') THEN NOW()
            ELSE last_verification_at
          END
        WHERE archive_id=%s
        """,
        (
            state,
            Jsonb(verification) if verification is not None else None,
            state,
            state,
            state,
            archive_id,
        ),
    )


def postgres_query(dataset):
    if dataset == "telemetry_samples":
        return """
        SELECT
          id, observed_at, received_at, source_identity, device_id,
          shelf_id, frame_id, panel_id, breaker_id, raw_point_id,
          message_id, state, voltage_v, current_a, power_w, energy_kwh,
          raw_current_a, current_calibration_factor, current_calibration_version,
          to_jsonb(t)::text AS semantic_json
        FROM telemetry_samples AS t
        WHERE observed_at >= %s AND observed_at < %s
        ORDER BY observed_at, source_identity, breaker_id, raw_point_id, id
        """
    if dataset == "telemetry_entity_samples":
        return """
        SELECT
          target_id, target_type, source_identity, binding_id, received_at,
          sample::text AS sample_json,
          to_jsonb(t)::text AS semantic_json
        FROM telemetry_entity_samples AS t
        WHERE received_at >= %s AND received_at < %s
        ORDER BY received_at, source_identity, target_type, target_id, binding_id
        """
    raise ValueError("unsupported canonical RAW dataset")


def normalize_postgres_row(columns, row):
    result = dict(zip(columns, row))
    for key, value in list(result.items()):
        if isinstance(value, datetime):
            result[key] = value
        elif isinstance(value, (dict, list)):
            result[key] = canonical_json(value)
    return result


def postgres_batches(dsn, dataset, start, end, batch_size):
    conn = psycopg.connect(dsn)
    cursor = conn.cursor(name=f"archive_{uuid.uuid4().hex}", withhold=False)
    cursor.itersize = batch_size
    cursor.execute(postgres_query(dataset), (start, end))
    columns = [description.name for description in cursor.description]
    try:
        while True:
            rows = cursor.fetchmany(batch_size)
            if not rows:
                break
            yield [normalize_postgres_row(columns, row) for row in rows]
    finally:
        cursor.close()
        conn.close()


def mongo_source_count(uri, database, start, end):
    client = MongoClient(uri, serverSelectionTimeoutMS=5000)
    try:
        return int(
            client[database]["industrial_events"].count_documents(
                {
                    "receivedAt": {
                        "$gte": iso_z(start),
                        "$lt": iso_z(end),
                    }
                }
            )
        )
    finally:
        client.close()


def mongo_batches(uri, database, start, end, batch_size):
    client = MongoClient(uri, serverSelectionTimeoutMS=5000)
    collection = client[database]["industrial_events"]
    query = {
        "receivedAt": {
            "$gte": iso_z(start),
            "$lt": iso_z(end),
        }
    }
    cursor = (
        collection.find(query)
        .sort([("receivedAt", 1), ("eventId", 1)])
        .batch_size(batch_size)
    )
    batch = []
    try:
        for row in cursor:
            semantic = {key: value for key, value in row.items() if key != "_id"}
            batch.append(
                {
                    "eventId": str(row.get("eventId", "")),
                    "expiresAt": row.get("expiresAt"),
                    "hash": str(row.get("hash", "")),
                    "sourceIdentity": str(row.get("sourceIdentity", "")),
                    "protocol": str(row.get("protocol", "")),
                    "receivedAt": str(row.get("receivedAt", "")),
                    "envelopeJson": str(row.get("envelopeJson", "")),
                    "semantic_json": canonical_json(semantic),
                }
            )
            if len(batch) >= batch_size:
                yield batch
                batch = []
        if batch:
            yield batch
    finally:
        client.close()


def row_probe(row):
    semantic = row.get("semantic_json")
    if semantic is None:
        semantic = canonical_json(row)
    return sha256_bytes(str(semantic).encode("utf-8"))


def write_parquet_objects(
    backend,
    archive_dir,
    batches,
    max_rows_per_object,
):
    archive_dir.mkdir(parents=True, exist_ok=False)
    objects = []
    writer = None
    temp_path = None
    final_path = None
    schema = None
    rows_in_object = 0
    total_rows = 0
    object_index = 0
    first_probe = None
    last_probe = None

    def close_object():
        nonlocal writer, temp_path, final_path, rows_in_object
        nonlocal first_probe, last_probe, object_index
        if writer is None:
            return
        writer.close()
        os.replace(temp_path, final_path)
        checksum = sha256_file(final_path)
        size = final_path.stat().st_size
        parquet = pq.ParquetFile(final_path)
        if parquet.metadata.num_rows != rows_in_object:
            raise ArchiveRowCountError("Parquet row count differs after finalization")
        read_schema = parquet.schema_arrow
        if read_schema != schema:
            raise ArchiveSchemaError("Parquet readback schema differs from writer schema")

        first_table = parquet.read_row_group(0, columns=["semantic_json"])
        last_group = parquet.metadata.num_row_groups - 1
        last_table = parquet.read_row_group(last_group, columns=["semantic_json"])
        first_value = first_table.column("semantic_json")[0].as_py()
        last_value = last_table.column("semantic_json")[last_table.num_rows - 1].as_py()
        if sha256_bytes(str(first_value).encode()) != first_probe:
            raise ArchiveReadbackError("first-row semantic probe mismatch")
        if sha256_bytes(str(last_value).encode()) != last_probe:
            raise ArchiveReadbackError("last-row semantic probe mismatch")

        objects.append(
            {
                "objectIndex": object_index,
                "locator": str(final_path.relative_to(backend.root)),
                "rowCount": rows_in_object,
                "compressedBytes": size,
                "sha256": checksum,
                "schemaFingerprint": sha256_bytes(
                    str(read_schema).encode("utf-8")
                ),
                "firstProbeSha256": first_probe,
                "lastProbeSha256": last_probe,
            }
        )
        object_index += 1
        writer = None
        rows_in_object = 0
        first_probe = None
        last_probe = None

    for batch in batches:
        if not batch:
            continue
        position = 0
        while position < len(batch):
            if writer is None:
                remaining = min(max_rows_per_object, len(batch) - position)
                initial = batch[position : position + remaining]
                table = pa.Table.from_pylist(initial)
                schema = table.schema
                temp_path = archive_dir / f"part-{object_index:05d}.parquet.staging"
                final_path = archive_dir / f"part-{object_index:05d}.parquet"
                writer = pq.ParquetWriter(
                    temp_path,
                    schema,
                    compression=PARQUET_COMPRESSION,
                    write_statistics=True,
                )
                writer.write_table(table)
                rows_in_object += len(initial)
                total_rows += len(initial)
                first_probe = row_probe(initial[0])
                last_probe = row_probe(initial[-1])
                position += len(initial)
            else:
                room = max_rows_per_object - rows_in_object
                take = min(room, len(batch) - position)
                selected = batch[position : position + take]
                table = pa.Table.from_pylist(selected, schema=schema)
                writer.write_table(table)
                rows_in_object += len(selected)
                total_rows += len(selected)
                last_probe = row_probe(selected[-1])
                position += take
            if rows_in_object >= max_rows_per_object:
                close_object()

    close_object()
    if total_rows == 0:
        raise ArchiveRowCountError("archive cohort contains zero rows")
    return objects, total_rows


def manifest_bytes(
    archive_id,
    dataset,
    source_class,
    start,
    end,
    policy,
    backend,
    chunks,
    p5_refs,
    p3_refs,
    objects,
    source_schema,
    verification,
):
    manifest = {
        "archiveId": str(archive_id),
        "archiveVersion": ARCHIVE_VERSION,
        "dataset": dataset,
        "sourceClass": source_class,
        "sourceSchemaVersion": source_schema,
        "from": start.isoformat(),
        "to": end.isoformat(),
        "policy": policy,
        "backend": {
            "type": "FILESYSTEM",
            "identity": backend.identity,
        },
        "codec": PARQUET_COMPRESSION.upper(),
        "sourceChunks": chunks,
        "p5MigrationRefs": p5_refs,
        "p3RollupRefs": p3_refs,
        "rowCount": sum(obj["rowCount"] for obj in objects),
        "compressedBytes": sum(obj["compressedBytes"] for obj in objects),
        "objects": objects,
        "createdAt": utcnow().isoformat(),
        "exporterVersion": ARCHIVE_VERSION,
        "verification": verification,
        "lifecycle": "VERIFIED",
    }
    return (
        canonical_json(manifest).encode("utf-8"),
        manifest,
    )


def source_schema_fingerprint(conn, dataset):
    if dataset == "industrial_events":
        return "mongo-industrial-events-semantic-v1"
    rows = conn.execute(
        """
        SELECT column_name, data_type, udt_name, is_nullable
        FROM information_schema.columns
        WHERE table_schema='public' AND table_name=%s
        ORDER BY ordinal_position
        """,
        (dataset,),
    ).fetchall()
    if not rows:
        raise ArchiveSchemaError("source schema not found")
    return sha256_bytes(canonical_json(rows).encode())


def export_archive(args):
    dsn = os.environ["TIMESCALE_DSN"]
    start = parse_time(args.from_time)
    end = parse_time(args.to_time)
    if end <= start:
        raise ValueError("archive range must be non-empty")

    dataset = args.dataset
    source_class = args.source_class
    policy = args.policy
    if source_class == "CANONICAL_RAW" and dataset not in (
        "telemetry_samples",
        "telemetry_entity_samples",
    ):
        raise ValueError("unsupported CANONICAL_RAW dataset")
    if source_class == "SOURCE_CAPTURE" and dataset != "industrial_events":
        raise ValueError("SOURCE_CAPTURE v1 exports industrial_events")

    backend = FilesystemBackend.from_environment()
    if policy == "REQUIRED":
        backend.assert_required_separation()

    archive_id = uuid.uuid4()
    archive_dir = backend.archive_dir(dataset, archive_id, start)
    chunks = []
    with psycopg.connect(dsn) as conn:
        p5_refs, p3_refs = frozen_evidence(conn, start, end)
        if source_class == "CANONICAL_RAW":
            chunks = source_chunks(conn, dataset, start, end)
        else:
            source_capture_ttl_evidence(conn, start, end, policy == "REQUIRED")
        source_schema = source_schema_fingerprint(conn, dataset)
        create_catalog(
            conn,
            archive_id,
            dataset,
            source_class,
            start,
            end,
            policy,
            backend,
            chunks,
            p5_refs,
            p3_refs,
        )
        set_state(conn, archive_id, "EXPORTING")

    try:
        if source_class == "CANONICAL_RAW":
            batches = postgres_batches(
                dsn,
                dataset,
                start,
                end,
                args.batch_size,
            )
        else:
            mongo_uri = os.environ["MONGODB_URI"]
            mongo_db = os.environ["MONGODB_DB_NAME"]
            source_count_before = mongo_source_count(mongo_uri, mongo_db, start, end)
            batches = mongo_batches(
                mongo_uri,
                mongo_db,
                start,
                end,
                args.batch_size,
            )

        objects, row_count = write_parquet_objects(
            backend,
            archive_dir,
            batches,
            args.max_rows_per_object,
        )

        with psycopg.connect(dsn) as conn:
            set_state(conn, archive_id, "STAGED")
            set_state(conn, archive_id, "VERIFYING")

            if source_class == "CANONICAL_RAW":
                source_count = int(
                    conn.execute(
                        f"""
                        SELECT count(*)
                        FROM {dataset}
                        WHERE {"observed_at" if dataset == "telemetry_samples" else "received_at"}
                          >= %s
                          AND {"observed_at" if dataset == "telemetry_samples" else "received_at"}
                          < %s
                        """,
                        (start, end),
                    ).fetchone()[0]
                )
            else:
                source_count_after = mongo_source_count(
                    mongo_uri, mongo_db, start, end
                )
                if source_count_before != source_count_after:
                    raise ArchiveRowCountError(
                        "SOURCE CAPTURE changed during export; retry before TTL mutation"
                    )
                source_count = source_count_after
            if source_count != row_count:
                raise ArchiveRowCountError(
                    f"source row count {source_count} != archive row count {row_count}"
                )

            verification = {
                "L1ObjectIntegrity": True,
                "L2StructuralIntegrity": True,
                "L3DatasetIntegrity": True,
                "L4ContentProbes": True,
                "L5RestoreMechanismCertified": bool(args.l5_certified),
                "sourceRowCount": source_count,
                "archiveRowCount": row_count,
                "verifiedAt": utcnow().isoformat(),
            }
            set_state(conn, archive_id, "VERIFIED", verification)

            for obj in objects:
                conn.execute(
                    """
                    INSERT INTO telemetry_archive_objects (
                      archive_id, object_index, object_locator,
                      row_count, compressed_bytes, sha256,
                      schema_fingerprint, first_key, last_key, verification
                    ) VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)
                    """,
                    (
                        archive_id,
                        obj["objectIndex"],
                        obj["locator"],
                        obj["rowCount"],
                        obj["compressedBytes"],
                        obj["sha256"],
                        obj["schemaFingerprint"],
                        Jsonb({"semanticSha256": obj["firstProbeSha256"]}),
                        Jsonb({"semanticSha256": obj["lastProbeSha256"]}),
                        Jsonb(
                            {
                                "checksumReadback": True,
                                "schemaReadback": True,
                                "semanticProbes": True,
                            }
                        ),
                    ),
                )

            data, manifest = manifest_bytes(
                archive_id,
                dataset,
                source_class,
                start,
                end,
                policy,
                backend,
                chunks,
                p5_refs,
                p3_refs,
                objects,
                source_schema,
                verification,
            )
            temp_manifest = archive_dir / "manifest.json.staging"
            final_manifest = archive_dir / "manifest.json"
            temp_manifest.write_bytes(data)
            os.replace(temp_manifest, final_manifest)
            readback = backend.read_bytes(final_manifest)
            if readback != data:
                raise ArchiveReadbackError("manifest readback mismatch")
            manifest_sha = sha256_bytes(readback)
            manifest_locator = str(final_manifest.relative_to(backend.root))

            conn.execute(
                """
                UPDATE telemetry_archive_catalog
                SET manifest_locator=%s,
                  manifest_sha256=%s,
                  row_count=%s,
                  compressed_bytes=%s,
                  verification=%s,
                  state='COMMITTED',
                  committed_at=NOW(),
                  last_verification_at=NOW(),
                  updated_at=NOW()
                WHERE archive_id=%s
                  AND state='VERIFIED'
                """,
                (
                    manifest_locator,
                    manifest_sha,
                    row_count,
                    sum(obj["compressedBytes"] for obj in objects),
                    Jsonb(verification),
                    archive_id,
                ),
            )

        return {
            "archiveId": str(archive_id),
            "state": "COMMITTED",
            "manifest": manifest_locator,
            "manifestSha256": manifest_sha,
            "rowCount": row_count,
            "objects": len(objects),
        }
    except Exception as error:
        state = getattr(error, "state", "FAILED_EXPORT")
        try:
            with psycopg.connect(dsn) as conn:
                set_state(
                    conn,
                    archive_id,
                    state,
                    {
                        "error": str(error),
                        "failedAt": utcnow().isoformat(),
                    },
                )
        finally:
            if archive_dir.exists() and state != "COMMITTED":
                shutil.rmtree(archive_dir, ignore_errors=True)
        raise


def verify_archive(args):
    dsn = os.environ["TIMESCALE_DSN"]
    backend = FilesystemBackend.from_environment()
    archive_id = uuid.UUID(args.archive_id)
    with psycopg.connect(dsn) as conn:
        row = conn.execute(
            """
            SELECT manifest_locator, manifest_sha256, state, row_count
            FROM telemetry_archive_catalog
            WHERE archive_id=%s
            """,
            (archive_id,),
        ).fetchone()
        if not row:
            raise ValueError("archive not found")
        if row[2] != "COMMITTED":
            raise ArchiveError("archive is not COMMITTED")
        manifest_path = backend.root / row[0]
        data = backend.read_bytes(manifest_path)
        if sha256_bytes(data) != row[1]:
            raise ArchiveChecksumError("manifest checksum mismatch")
        manifest = json.loads(data)
        if int(manifest.get("rowCount", -1)) != int(row[3]):
            raise ArchiveRowCountError("catalog/manifest row count mismatch")
        for obj in manifest["objects"]:
            path = backend.root / obj["locator"]
            if sha256_file(path) != obj["sha256"]:
                raise ArchiveChecksumError(f"object checksum mismatch: {obj['locator']}")
            parquet = pq.ParquetFile(path)
            if parquet.metadata.num_rows != int(obj["rowCount"]):
                raise ArchiveRowCountError(f"object row count mismatch: {obj['locator']}")
        verification = {
            "reverifiedAt": utcnow().isoformat(),
            "manifestChecksum": True,
            "objectChecksums": True,
            "rowCounts": True,
        }
        conn.execute(
            """
            UPDATE telemetry_archive_catalog
            SET last_verification_at=NOW(),
              verification=verification || %s,
              updated_at=NOW()
            WHERE archive_id=%s
            """,
            (Jsonb(verification), archive_id),
        )
    return {"archiveId": str(archive_id), "state": "COMMITTED", **verification}


def forensic_export(args):
    backend = FilesystemBackend.from_environment()
    archive_id = uuid.UUID(args.archive_id)
    dsn = os.environ["TIMESCALE_DSN"]
    with psycopg.connect(dsn) as conn:
        row = conn.execute(
            """
            SELECT manifest_locator, state
            FROM telemetry_archive_catalog
            WHERE archive_id=%s
            """,
            (archive_id,),
        ).fetchone()
        if not row or row[1] != "COMMITTED":
            raise ArchiveError("archive is not COMMITTED")
        manifest = json.loads((backend.root / row[0]).read_bytes())

    output = Path(args.output).resolve()
    output.parent.mkdir(parents=True, exist_ok=True)
    with open(output, "w", encoding="utf-8") as handle:
        for obj in manifest["objects"]:
            table = pq.read_table(backend.root / obj["locator"], columns=["semantic_json"])
            for value in table.column("semantic_json").to_pylist():
                handle.write(str(value))
                handle.write("\n")
    return {
        "archiveId": str(archive_id),
        "mode": "FORENSIC_EXPORT",
        "output": str(output),
        "rows": manifest["rowCount"],
    }


def isolated_rehydrate(args):
    backend = FilesystemBackend.from_environment()
    archive_id = uuid.UUID(args.archive_id)
    dsn = os.environ["TIMESCALE_DSN"]
    target_root = Path(args.output_root).resolve()
    namespace = target_root / f"archive-{archive_id}"

    with psycopg.connect(dsn) as conn:
        row = conn.execute(
            """
            SELECT manifest_locator, state
            FROM telemetry_archive_catalog
            WHERE archive_id=%s
            """,
            (archive_id,),
        ).fetchone()
        if not row or row[1] != "COMMITTED":
            raise ArchiveError("archive is not COMMITTED")
        manifest_bytes_value = (backend.root / row[0]).read_bytes()
        manifest = json.loads(manifest_bytes_value)
        restore_id = uuid.uuid4()
        conn.execute(
            """
            INSERT INTO telemetry_archive_restore_runs (
              restore_run_id, archive_id, mode, target_namespace,
              status, requested_by, started_at
            ) VALUES (
              %s,%s,'ISOLATED_REHYDRATION',%s,'RUNNING',%s,NOW()
            )
            """,
            (
                restore_id,
                archive_id,
                str(namespace),
                args.requested_by,
            ),
        )

    if namespace.exists():
        raise ArchiveBackendError("isolated rehydration namespace already exists")
    namespace.mkdir(parents=True, exist_ok=False)
    try:
        copied_rows = 0
        for obj in manifest["objects"]:
            source = backend.root / obj["locator"]
            if sha256_file(source) != obj["sha256"]:
                raise ArchiveChecksumError(
                    f"object checksum mismatch before rehydration: {obj['locator']}"
                )
            destination = namespace / Path(obj["locator"]).name
            shutil.copyfile(source, destination)
            if sha256_file(destination) != obj["sha256"]:
                raise ArchiveChecksumError(
                    f"rehydrated object checksum mismatch: {destination.name}"
                )
            parquet = pq.ParquetFile(destination)
            copied_rows += parquet.metadata.num_rows

        if copied_rows != int(manifest["rowCount"]):
            raise ArchiveRowCountError("rehydrated row count mismatch")

        receipt = {
            "restoreRunId": str(restore_id),
            "archiveId": str(archive_id),
            "mode": "ISOLATED_REHYDRATION",
            "namespace": str(namespace),
            "rows": copied_rows,
            "activeRawModified": False,
            "p1Modified": False,
            "p2Modified": False,
            "livePublished": False,
            "verifiedAt": utcnow().isoformat(),
        }
        (namespace / "rehydration-receipt.json").write_text(
            canonical_json(receipt),
            encoding="utf-8",
        )
        with psycopg.connect(dsn) as conn:
            conn.execute(
                """
                UPDATE telemetry_archive_restore_runs
                SET status='VERIFIED', evidence=%s, completed_at=NOW()
                WHERE restore_run_id=%s
                """,
                (Jsonb(receipt), restore_id),
            )
            conn.execute(
                """
                UPDATE telemetry_archive_catalog
                SET restore_status='VERIFIED_ISOLATED_REHYDRATION',
                  updated_at=NOW()
                WHERE archive_id=%s
                """,
                (archive_id,),
            )
        return receipt
    except Exception as error:
        shutil.rmtree(namespace, ignore_errors=True)
        with psycopg.connect(dsn) as conn:
            conn.execute(
                """
                UPDATE telemetry_archive_restore_runs
                SET status='FAILED',
                  evidence=%s,
                  completed_at=NOW()
                WHERE restore_run_id=%s
                """,
                (
                    Jsonb(
                        {
                            "error": str(error),
                            "failedAt": utcnow().isoformat(),
                            "activeRawModified": False,
                        }
                    ),
                    restore_id,
                ),
            )
        raise


def parser():
    root = argparse.ArgumentParser()
    sub = root.add_subparsers(dest="command", required=True)

    export = sub.add_parser("export")
    export.add_argument("--dataset", required=True)
    export.add_argument(
        "--source-class",
        choices=["CANONICAL_RAW", "SOURCE_CAPTURE"],
        required=True,
    )
    export.add_argument("--from", dest="from_time", required=True)
    export.add_argument("--to", dest="to_time", required=True)
    export.add_argument(
        "--policy",
        choices=["NONE", "OPTIONAL", "REQUIRED"],
        required=True,
    )
    export.add_argument("--batch-size", type=int, default=5000)
    export.add_argument("--max-rows-per-object", type=int, default=500000)
    export.add_argument("--l5-certified", action="store_true")

    verify = sub.add_parser("verify")
    verify.add_argument("--archive-id", required=True)

    forensic = sub.add_parser("forensic-export")
    forensic.add_argument("--archive-id", required=True)
    forensic.add_argument("--output", required=True)

    rehydrate = sub.add_parser("rehydrate")
    rehydrate.add_argument("--archive-id", required=True)
    rehydrate.add_argument("--output-root", required=True)
    rehydrate.add_argument("--requested-by")

    return root


def main():
    args = parser().parse_args()
    if getattr(args, "batch_size", 1) <= 0:
        raise ValueError("batch size must be positive")
    if getattr(args, "max_rows_per_object", 1) <= 0:
        raise ValueError("max rows per object must be positive")

    if args.command == "export":
        result = export_archive(args)
    elif args.command == "verify":
        result = verify_archive(args)
    elif args.command == "forensic-export":
        result = forensic_export(args)
    else:
        result = isolated_rehydrate(args)
    print(json.dumps(result, sort_keys=True, default=str))


if __name__ == "__main__":
    try:
        main()
    except Exception as error:
        print(
            json.dumps(
                {
                    "status": "FAILED",
                    "error": str(error),
                    "type": type(error).__name__,
                },
                sort_keys=True,
            ),
            file=sys.stderr,
        )
        raise
