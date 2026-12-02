import { createHash } from 'node:crypto';
import type { Db, MongoClient } from 'mongodb';
import type { ObservationBatch, Signal } from '@/modules/telemetry/domain/industrial/observations';
import {
  presentTrap,
  trapCursor,
  type TrapPage,
} from '@/modules/telemetry/domain/industrial/trap-view';

export interface CatalogSignal extends Signal {
  firstSeenAt: string;
  lastSeenAt: string;
  activatedAt: string | null;
  resolvedAt: string | null;
  alarmObservedAt?: string | null;
  lastObservation?: Pick<
    Signal,
    'eventId' | 'receivedAt' | 'observedAt' | 'quality' | 'rawType' | 'rawValue' | 'profileVersion'
  >;
}
export interface ObservationStore {
  commit(batch: ObservationBatch): Promise<'committed' | 'duplicate'>;
  list(
    sourceIdentity?: string,
    limit?: number,
    targetId?: string,
    afterSignalId?: string,
  ): Promise<CatalogSignal[]>;
  history(
    signalId: string,
    before: string,
    limit: number,
    beforeEventId?: string,
  ): Promise<Signal[]>;
  event(eventId: string): Promise<ObservationBatch['envelope'] | null>;
  byIds(ids: readonly string[]): Promise<CatalogSignal[]>;
  listTraps(
    sources: readonly string[],
    limit: number,
    cursor?: { receivedAt: string; id: string },
  ): Promise<TrapPage>;
}
export function advanceSignal(previous: CatalogSignal | undefined, next: Signal): CatalogSignal {
  const firstSeenAt = previous?.firstSeenAt ?? next.receivedAt;
  const lastSeenAt =
    previous && previous.lastSeenAt > next.receivedAt ? previous.lastSeenAt : next.receivedAt;
  const cursor = previous?.lastObservation?.observedAt ?? previous?.observedAt;
  if (cursor && cursor > next.observedAt) return { ...previous!, lastSeenAt };
  const lastObservation = {
    eventId: next.eventId,
    receivedAt: next.receivedAt,
    observedAt: next.observedAt,
    quality: next.quality,
    rawType: next.rawType,
    rawValue: next.rawValue,
    profileVersion: next.profileVersion,
  };
  // An unrecognized field/profile downgrade cannot erase previously interpreted evidence.
  if (
    previous &&
    previous.kind !== 'unknown' &&
    (next.kind === 'unknown' || next.quality === 'UNKNOWN')
  )
    return { ...previous, quality: 'UNKNOWN', lastSeenAt, lastObservation };
  const alarmState =
    next.kind === 'alarm' && (next.alarmState === 'UNKNOWN' || next.alarmState === null)
      ? (previous?.alarmState ?? 'UNKNOWN')
      : next.alarmState;
  return {
    ...next,
    lastObservation,
    alarmObservedAt:
      next.kind === 'alarm' && ['ACTIVE', 'RESOLVED'].includes(next.alarmState ?? '')
        ? next.observedAt
        : (previous?.alarmObservedAt ?? null),
    alarmState,
    firstSeenAt,
    lastSeenAt,
    activatedAt:
      alarmState === 'ACTIVE'
        ? previous?.alarmState === 'ACTIVE'
          ? previous.activatedAt
          : next.observedAt
        : (previous?.activatedAt ?? null),
    resolvedAt:
      alarmState === 'RESOLVED'
        ? previous?.alarmState === 'RESOLVED'
          ? previous.resolvedAt
          : next.observedAt
        : (previous?.resolvedAt ?? null),
  };
}
function fingerprint(batch: ObservationBatch) {
  const { receivedAt: _received, captureId: _captureId, ...rest } = batch.envelope;
  void _received;
  void _captureId;
  return createHash('sha256').update(JSON.stringify(rest)).digest('hex');
}

/** Lab/test repository only. Production runtime always uses transactional MongoDB. */
export class MemoryObservationStore implements ObservationStore {
  readonly events = new Map<string, ObservationBatch>();
  private readonly hashes = new Map<string, string>();
  private readonly signals = new Map<string, CatalogSignal>();
  async commit(batch: ObservationBatch): Promise<'committed' | 'duplicate'> {
    const hash = fingerprint(batch);
    if (this.events.has(batch.id)) {
      if (this.hashes.get(batch.id) !== hash) throw new Error('Industrial message ID conflict');
      return 'duplicate';
    }
    this.events.set(batch.id, structuredClone(batch));
    this.hashes.set(batch.id, hash);
    for (const signal of batch.signals)
      this.signals.set(signal.id, advanceSignal(this.signals.get(signal.id), signal));
    return 'committed';
  }
  async byIds(ids: readonly string[]) {
    return [...this.signals.values()].filter((s) => ids.includes(s.id));
  }
  async history(signalId: string, before: string, limit: number, beforeEventId?: string) {
    return [...this.events.values()]
      .flatMap((b) => b.signals)
      .filter(
        (s) =>
          s.id === signalId &&
          (s.receivedAt < before ||
            (s.receivedAt === before && Boolean(beforeEventId) && s.eventId < beforeEventId!)),
      )
      .sort(
        (a, b) => b.receivedAt.localeCompare(a.receivedAt) || b.eventId.localeCompare(a.eventId),
      )
      .slice(0, limit);
  }
  async event(eventId: string) {
    return this.events.get(eventId)?.envelope ?? null;
  }
  async listTraps(
    sources: readonly string[],
    limit: number,
    cursor?: { receivedAt: string; id: string },
  ): Promise<TrapPage> {
    if (!sources.length) return { events: [], nextCursor: null };
    const batches = [...this.events.values()]
      .filter(
        (batch) =>
          sources.includes(batch.envelope.sourceIdentity) &&
          batch.envelope.protocol === 'SNMP' &&
          ['trap', 'inform'].includes(batch.envelope.transport) &&
          (!cursor ||
            batch.envelope.receivedAt < cursor.receivedAt ||
            (batch.envelope.receivedAt === cursor.receivedAt && batch.id < cursor.id)),
      )
      .sort(
        (a, b) =>
          b.envelope.receivedAt.localeCompare(a.envelope.receivedAt) || b.id.localeCompare(a.id),
      );
    const events = batches.slice(0, limit).flatMap((batch) => {
      const result = presentTrap(batch.id, batch.envelope, batch.signals);
      return result ? [result] : [];
    });
    const last = batches[limit - 1];
    return {
      events,
      nextCursor:
        batches.length > limit && last ? trapCursor(last.envelope.receivedAt, last.id) : null,
    };
  }
  async list(sourceIdentity?: string, limit = 1000, targetId?: string, afterSignalId?: string) {
    return [...this.signals.values()]
      .filter(
        (s) =>
          (!sourceIdentity || s.sourceIdentity === sourceIdentity) &&
          (!targetId || s.targetId === targetId) &&
          (!afterSignalId || s.id > afterSignalId),
      )
      .sort((a, b) => a.id.localeCompare(b.id))
      .slice(0, limit);
  }
}

export class MongoObservationStore implements ObservationStore {
  constructor(
    private readonly db: Db,
    private readonly client: MongoClient,
    private readonly retentionDays = 90,
  ) {
    if (!Number.isInteger(retentionDays) || retentionDays < 1 || retentionDays > 3650)
      throw new Error('Invalid industrial retention days');
  }
  async initialize() {
    await this.db
      .collection('industrial_events')
      .createIndex({ expiresAt: 1 }, { expireAfterSeconds: 0 });
    await this.db
      .collection('industrial_signal_history')
      .createIndex({ expiresAt: 1 }, { expireAfterSeconds: 0 });
    await this.db
      .collection('industrial_delivery_status')
      .createIndex({ key: 1 }, { unique: true });
    await this.db
      .collection('industrial_timescale_outbox')
      .createIndex({ deliveryId: 1 }, { unique: true });
    await this.db
      .collection('industrial_timescale_outbox')
      .createIndex({ availableAt: 1, createdAt: 1 });
    await this.db
      .collection('telemetry_canonical_outbox')
      .createIndex({ deliveryId: 1 }, { unique: true });
    await this.db
      .collection('telemetry_canonical_outbox')
      .createIndex({ availableAt: 1, createdAt: 1 });
    await this.db
      .collection('telemetry_canonical_outbox')
      .createIndex({ sourceIdentity: 1, createdAt: 1 });
    await this.db.collection('industrial_sources').createIndex({ key: 1 }, { unique: true });
    await this.db.collection('industrial_events').createIndex({ eventId: 1 }, { unique: true });
    await this.db
      .collection('industrial_events')
      .createIndex({ sourceIdentity: 1, receivedAt: -1, eventId: -1 });
    await this.db
      .collection('industrial_signal_history')
      .createIndex({ eventId: 1, 'signal.kind': 1 });
    await this.db.collection('industrial_signals').createIndex({ signalId: 1 }, { unique: true });
    await this.db
      .collection('industrial_events')
      .createIndex({ sourceIdentity: 1, receivedAt: -1 });
    await this.db.collection('industrial_signals').createIndex({ sourceIdentity: 1, protocol: 1 });
    await this.db
      .collection('industrial_signal_history')
      .createIndex({ signalId: 1, observedAt: -1 });
  }
  async commit(batch: ObservationBatch): Promise<'committed' | 'duplicate'> {
    const hash = fingerprint(batch);
    const expiresAt = new Date(Date.now() + this.retentionDays * 86400000);
    const sourceKey = `${batch.envelope.protocol}:${batch.envelope.sourceIdentity}`;
    try {
      await this.db
        .collection('industrial_sources')
        .updateOne({ key: sourceKey }, { $setOnInsert: { revision: 0 } }, { upsert: true });
    } catch (error) {
      if (!error || typeof error !== 'object' || !('code' in error) || error.code !== 11000)
        throw error;
    }
    const session = this.client.startSession();
    try {
      return await session.withTransaction(async () => {
        // A write to the source cursor serializes retries and partial updates across replicas.
        await this.db
          .collection('industrial_sources')
          .updateOne(
            { key: sourceKey },
            { $inc: { revision: 1 }, $set: { lastReceivedAt: batch.envelope.receivedAt } },
            { session },
          );
        const events = this.db.collection('industrial_events');
        const old = await events.findOne({ eventId: batch.id }, { session });
        if (old) {
          if (old.hash !== hash) throw new Error('Industrial message ID conflict');
          return 'duplicate' as const;
        }
        // Raw is a JSON string: arbitrary MQTT keys never become MongoDB update paths.
        await events.insertOne(
          {
            eventId: batch.id,
            expiresAt,
            hash,
            sourceIdentity: batch.envelope.sourceIdentity,
            protocol: batch.envelope.protocol,
            receivedAt: batch.envelope.receivedAt,
            envelopeJson: JSON.stringify(batch.envelope),
          },
          { session },
        );
        if (batch.envelope.protocol === 'MQTT') {
          await this.db.collection('telemetry_canonical_outbox').insertOne(
            {
              deliveryId: batch.id,
              sourceIdentity: batch.envelope.sourceIdentity,
              createdAt: new Date(),
              availableAt: new Date(),
              attempts: 0,
              envelopeJson: JSON.stringify(batch.envelope),
            },
            { session },
          );
        }
        if (process.env.INDUSTRIAL_TIMESCALE_ENABLED === 'true') {
          const outbox = this.db.collection('industrial_timescale_outbox');
          for (let i = 0; i < batch.signals.length; i += 100) {
            await outbox.insertOne(
              {
                deliveryId: `${batch.id}:${i}`,
                createdAt: new Date(),
                availableAt: new Date(),
                attempts: 0,
                payloadJson: JSON.stringify({ signals: batch.signals.slice(i, i + 100) }),
              },
              { session },
            );
          }
        }
        const catalog = this.db.collection('industrial_signals');
        // One catalog read, one catalog write and one history write per capture.
        // The former per-signal find/update/insert loop generated hundreds of
        // sequential Mongo round trips inside a single MQTT transaction.
        const existing = await catalog
          .find({ signalId: { $in: batch.signals.map((signal) => signal.id) } }, { session })
          .toArray();
        const previousById = new Map(
          existing.map((doc) => [doc.signalId as string, doc.signal as CatalogSignal]),
        );
        const size = await catalog.countDocuments(
          { sourceIdentity: batch.envelope.sourceIdentity, protocol: batch.envelope.protocol },
          { session },
        );
        let added = 0;
        const catalogUpdates = [];
        const historyRows = [];
        for (const signal of batch.signals) {
          const previous = previousById.get(signal.id);
          if (!previous && size + ++added > 10000)
            throw new Error('Industrial source catalog limit exceeded');
          const next = advanceSignal(previous, signal);
          catalogUpdates.push({
            updateOne: {
              filter: { signalId: signal.id },
              update: {
                $set: {
                  sourceIdentity: signal.sourceIdentity,
                  protocol: signal.protocol,
                  signal: next,
                },
              },
              upsert: true,
            },
          });
          historyRows.push({
            signalId: signal.id,
            expiresAt,
            eventId: batch.id,
            observedAt: signal.observedAt,
            disposition:
              previous &&
              (previous.lastObservation?.observedAt ?? previous.observedAt) > signal.observedAt
                ? 'out_of_order'
                : 'applied',
            signal,
          });
          // Preserve sequential in-batch semantics if a profile repeats a signal ID.
          previousById.set(signal.id, next);
        }
        if (catalogUpdates.length) {
          await catalog.bulkWrite(catalogUpdates, { session, ordered: true });
          await this.db
            .collection('industrial_signal_history')
            .insertMany(historyRows, { session, ordered: true });
        }
        return 'committed' as const;
      });
    } finally {
      await session.endSession();
    }
  }
  async byIds(ids: readonly string[]): Promise<CatalogSignal[]> {
    const rows = await this.db
      .collection('industrial_signals')
      .find({ signalId: { $in: [...ids] } })
      .toArray();
    return rows.map((row) => row.signal as CatalogSignal);
  }
  async history(
    signalId: string,
    before: string,
    limit: number,
    beforeEventId?: string,
  ): Promise<Signal[]> {
    const rows = await this.db
      .collection('industrial_signal_history')
      .find({
        signalId,
        $or: [
          { 'signal.receivedAt': { $lt: before } },
          ...(beforeEventId
            ? [{ 'signal.receivedAt': before, eventId: { $lt: beforeEventId } }]
            : []),
        ],
      })
      .sort({ 'signal.receivedAt': -1, eventId: -1 })
      .limit(limit)
      .toArray();
    return rows.map((row) => row.signal as Signal);
  }
  async event(eventId: string) {
    const row = await this.db.collection('industrial_events').findOne({ eventId });
    return row ? (JSON.parse(row.envelopeJson as string) as ObservationBatch['envelope']) : null;
  }
  async listTraps(
    sources: readonly string[],
    limit: number,
    cursor?: { receivedAt: string; id: string },
  ): Promise<TrapPage> {
    if (!sources.length) return { events: [], nextCursor: null };
    // Historical events did not persist transport in a dedicated column.
    // Bounded scan supports those records without scanning the whole collection.
    const rows = await this.db
      .collection('industrial_events')
      .find({
        protocol: 'SNMP',
        sourceIdentity: { $in: [...sources] },
        ...(cursor
          ? {
              $or: [
                { receivedAt: { $lt: cursor.receivedAt } },
                { receivedAt: cursor.receivedAt, eventId: { $lt: cursor.id } },
              ],
            }
          : {}),
      })
      .sort({ receivedAt: -1, eventId: -1 })
      .limit(500)
      .toArray();
    const selected: { id: string; envelope: ObservationBatch['envelope'] }[] = [];
    let scanned = 0;
    for (const row of rows) {
      scanned++;
      try {
        const envelope = JSON.parse(row.envelopeJson as string) as ObservationBatch['envelope'];
        if (envelope.transport === 'trap' || envelope.transport === 'inform') {
          selected.push({ id: String(row.eventId), envelope });
        }
      } catch {
        /* Retained malformed legacy capture is not a valid trap. */
      }
      if (selected.length === limit) break;
    }
    const ids = selected.map((event) => event.id);
    const alarmRows = ids.length
      ? await this.db
          .collection('industrial_signal_history')
          .find({ eventId: { $in: ids }, 'signal.kind': 'alarm' })
          .project({ eventId: 1, signal: 1 })
          .limit(Math.min(500, ids.length * 24))
          .toArray()
      : [];
    const alarms = new Map<string, Signal[]>();
    for (const record of alarmRows) {
      const key = String(record.eventId);
      const list = alarms.get(key) ?? [];
      list.push(record.signal as Signal);
      alarms.set(key, list);
    }
    const events = selected.flatMap((event) => {
      const item = presentTrap(event.id, event.envelope, alarms.get(event.id) ?? []);
      return item ? [item] : [];
    });
    const last = rows[scanned - 1];
    return {
      events,
      nextCursor:
        last && (scanned < rows.length || rows.length === 500)
          ? trapCursor(String(last.receivedAt), String(last.eventId))
          : null,
    };
  }
  async list(
    sourceIdentity?: string,
    limit = 1000,
    targetId?: string,
    afterSignalId?: string,
  ): Promise<CatalogSignal[]> {
    const rows = await this.db
      .collection('industrial_signals')
      .find({
        ...(sourceIdentity ? { sourceIdentity } : {}),
        ...(targetId ? { 'signal.targetId': targetId } : {}),
        ...(afterSignalId ? { signalId: { $gt: afterSignalId } } : {}),
      })
      .sort({ signalId: 1 })
      .limit(limit)
      .toArray();
    return rows.map((row) => row.signal as CatalogSignal);
  }
}
