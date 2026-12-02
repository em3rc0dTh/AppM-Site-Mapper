import { randomUUID } from 'node:crypto';
import type { Envelope } from '@/modules/telemetry/domain/industrial/observations';
import { getMongoDatabase } from '@/shared/infrastructure/mongodb/client';
import { getProcessSingleton } from '@/shared/infrastructure/process-singleton';

export interface CanonicalProjectionDiagnostics {
  readonly status: 'OK' | 'DEGRADED' | 'UNAVAILABLE';
  readonly pending: number;
  readonly retrying: number;
  readonly lagSeconds: number;
  readonly failures: number;
  readonly lastDeliveryAt: string | null;
  readonly alerts: readonly string[];
}

export async function canonicalProjectionDiagnostics(): Promise<CanonicalProjectionDiagnostics> {
  try {
    const db = await getMongoDatabase();
    const queue = db.collection('telemetry_canonical_outbox');
    const [pending, oldest, retrying, state] = await Promise.all([
      queue.countDocuments(),
      queue.findOne({}, { sort: { createdAt: 1 } }),
      queue.countDocuments({ lastFailureAt: { $exists: true } }),
      db.collection('industrial_delivery_status').findOne({ key: 'canonical-telemetry' }),
    ]);
    const lagSeconds = oldest
      ? Math.max(0, (Date.now() - new Date(oldest.createdAt).getTime()) / 1000)
      : 0;
    const alerts = [
      ...(lagSeconds > 30 ? ['CANONICAL_PROJECTION_LAG'] : []),
      ...(retrying > 0 ||
      (state?.lastFailureAt &&
        (!state.lastDeliveryAt || state.lastFailureAt > state.lastDeliveryAt))
        ? ['CANONICAL_PROJECTION_FAILED']
        : []),
    ];
    return {
      status: alerts.length ? 'DEGRADED' : 'OK',
      pending,
      retrying,
      lagSeconds,
      failures: Number(state?.failures ?? 0),
      lastDeliveryAt:
        typeof state?.lastDeliveryAt === 'string' ? state.lastDeliveryAt : null,
      alerts,
    };
  } catch {
    return {
      status: 'UNAVAILABLE',
      pending: 0,
      retrying: 0,
      lagSeconds: 0,
      failures: 0,
      lastDeliveryAt: null,
      alerts: ['CANONICAL_PROJECTION_DIAGNOSTICS_UNAVAILABLE'],
    };
  }
}

function boundedPositiveInt(value: string | undefined, fallback: number, max: number): number {
  const parsed = Number(value);
  return Number.isInteger(parsed) && parsed > 0 ? Math.min(parsed, max) : fallback;
}

/**
 * P1/P2 projection queue.
 *
 * The queue record is inserted in the same Mongo transaction as SOURCE CAPTURE.
 * Delivery is intentionally globally ordered. The commissioned BFDB workload is
 * small enough that correctness beats concurrency here, and one worker prevents
 * two messages for the same energy identity from racing into PostgreSQL.
 */
export function startCanonicalProjectionDelivery(
  deliver: (envelope: Envelope) => Promise<'committed' | 'terminal_rejected'>,
): void {
  getProcessSingleton('telemetry-canonical-projection-delivery', () => {
    const owner = randomUUID();
    const batchesPerTick = boundedPositiveInt(
      process.env.TELEMETRY_CANONICAL_BATCHES_PER_TICK,
      100,
      1000,
    );
    const leaseMs = boundedPositiveInt(
      process.env.TELEMETRY_CANONICAL_LEASE_MS,
      60_000,
      300_000,
    );

    const tick = async () => {
      try {
        const db = await getMongoDatabase();
        const queue = db.collection('telemetry_canonical_outbox');
        const status = db.collection('industrial_delivery_status');
        let processed = 0;

        while (processed < batchesPerTick) {
          const row = await queue.findOneAndUpdate(
            { availableAt: { $lte: new Date() } },
            {
              $set: { owner, availableAt: new Date(Date.now() + leaseMs) },
              $inc: { attempts: 1 },
            },
            { sort: { createdAt: 1 }, returnDocument: 'after' },
          );
          if (!row) break;
          processed++;

          try {
            const envelope = JSON.parse(String(row.envelopeJson)) as Envelope;
            if (
              envelope.protocol !== 'MQTT' ||
              !envelope.topic ||
              !envelope.sourceIdentity ||
              !Number.isFinite(Date.parse(envelope.receivedAt))
            ) {
              throw new Error('INVALID_CANONICAL_OUTBOX_ENVELOPE');
            }

            const disposition = await deliver(envelope);
            await queue.deleteOne({ _id: row._id, owner });
            const now = new Date().toISOString();
            await status.updateOne(
              { key: 'canonical-telemetry' },
              {
                $set: {
                  lastDeliveryAt: now,
                  lastDisposition: disposition,
                },
              },
              { upsert: true },
            );
          } catch {
            const attempts = Math.max(1, Number(row.attempts ?? 1));
            const retryAt = new Date(
              Date.now() + Math.min(300_000, 1000 * 2 ** Math.min(attempts, 8)),
            );
            await queue.updateOne(
              { _id: row._id, owner },
              {
                $set: {
                  lastFailureAt: new Date(),
                  availableAt: retryAt,
                },
              },
            );
            await status.updateOne(
              { key: 'canonical-telemetry' },
              {
                $inc: { failures: 1 },
                $set: { lastFailureAt: new Date().toISOString() },
              },
              { upsert: true },
            );
            // Preserve strict FIFO after a failure. A later packet for the same
            // circuit must not leapfrog a failed earlier transition.
            break;
          }
        }
      } catch {
        // Mongo unavailable: all work remains durable and the next tick retries.
      } finally {
        setTimeout(() => void tick(), 1000).unref();
      }
    };

    void tick();
    return { owner };
  });
}
