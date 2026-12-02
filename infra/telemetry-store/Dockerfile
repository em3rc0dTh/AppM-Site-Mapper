FROM python:3.13-slim

WORKDIR /app

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY app.py industrial.py canonical.py rollups.py history_router.py migration.py lifecycle.py acceptance.py .
COPY p11-gates.json .
COPY init/002-entity-telemetry.sql .
COPY init/003-snmp-atomic-batches.sql .
COPY init/004-industrial-observations.sql .
COPY init/005-snmp-feed-energy.sql .
COPY init/006-current-calibration.sql .
COPY init/007-canonical-current-energy.sql .
COPY init/008-historical-rollups.sql .
COPY init/009-history-router.sql .
COPY init/010-migration-ledger.sql .
COPY init/011-storage-guardian.sql .
COPY init/012-cold-archive.sql .\nCOPY init/013-timescale-lifecycle.sql .\nCOPY init/014-capacity-measurements.sql .
COPY init/015-acceptance-gates.sql .
COPY init/016-guardian-controls.sql .

EXPOSE 8080

CMD ["python", "app.py"]
