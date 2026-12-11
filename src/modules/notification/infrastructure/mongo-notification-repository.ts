import type { Collection, Db, Document, Filter } from 'mongodb';

import type { NotificationRepository } from '@/modules/notification/application/notification-repository';
import type { NotificationDelivery } from '@/modules/notification/domain/entities';

type DeliveryDocument = NotificationDelivery & Document;

function withoutMongoId<T>(document: T & Document): T {
  const copy = { ...document } as Record<string, unknown>;
  delete copy._id;
  return copy as T;
}

export class MongoNotificationRepository implements NotificationRepository {
  private readonly deliveries: Collection<DeliveryDocument>;

  constructor(database: Db) {
    this.deliveries = database.collection<DeliveryDocument>('notification_deliveries');
  }

  async enqueue(deliveries: readonly NotificationDelivery[]): Promise<void> {
    if (!deliveries.length) return;
    await this.deliveries.bulkWrite(
      deliveries.map((delivery) => ({
        updateOne: {
          filter: { id: delivery.id },
          update: { $setOnInsert: delivery },
          upsert: true,
        },
      })),
      { ordered: false },
    );
  }

  async claimDue(
    now: string,
    limit: number,
    leaseUntil: string,
  ): Promise<readonly NotificationDelivery[]> {
    const filter: Filter<DeliveryDocument> = {
      $or: [
        {
          state: { $in: ['PENDING', 'RETRYING'] },
          nextAttemptAt: { $lte: now },
          $or: [{ leaseUntil: { $exists: false } }, { leaseUntil: { $lte: now } }],
        },
        {
          state: 'DISPATCHING',
          leaseUntil: { $lte: now },
        },
      ],
    };
    const candidates = await this.deliveries
      .find(filter)
      .sort({ nextAttemptAt: 1, id: 1 })
      .limit(Math.max(1, Math.min(limit, 500)))
      .toArray();
    const claimed: NotificationDelivery[] = [];

    for (const candidate of candidates) {
      let claimFilter: Filter<DeliveryDocument>;
      if (candidate.state === 'DISPATCHING') {
        if (!candidate.leaseUntil) continue;
        claimFilter = {
          id: candidate.id,
          state: 'DISPATCHING',
          leaseUntil: candidate.leaseUntil,
        };
      } else {
        claimFilter = {
          id: candidate.id,
          state: candidate.state,
          nextAttemptAt: candidate.nextAttemptAt,
          $or: [{ leaseUntil: { $exists: false } }, { leaseUntil: { $lte: now } }],
        };
      }
      const result = await this.deliveries.updateOne(
        claimFilter,
        {
          $set: {
            state: 'DISPATCHING',
            leaseUntil,
            updatedAt: now,
          },
          $inc: { attempt: 1 },
        },
      );
      if (result.modifiedCount !== 1) continue;
      const base = withoutMongoId<NotificationDelivery>(candidate);
      claimed.push({
        ...base,
        state: 'DISPATCHING',
        leaseUntil,
        attempt: base.attempt + 1,
        updatedAt: now,
      });
    }
    return claimed;
  }

  async markDelivered(id: string, deliveredAt: string): Promise<void> {
    await this.deliveries.updateOne(
      { id },
      {
        $set: { state: 'DELIVERED', deliveredAt, updatedAt: deliveredAt },
        $unset: { leaseUntil: '', lastError: '' },
      },
    );
  }

  async markRetry(
    id: string,
    nextAttemptAt: string,
    error: { readonly code: string; readonly message: string },
  ): Promise<void> {
    await this.deliveries.updateOne(
      { id },
      {
        $set: {
          state: 'RETRYING',
          nextAttemptAt,
          lastError: error,
          updatedAt: new Date().toISOString(),
        },
        $unset: { leaseUntil: '' },
      },
    );
  }

  async markFailed(
    id: string,
    failedAt: string,
    error: { readonly code: string; readonly message: string },
  ): Promise<void> {
    await this.deliveries.updateOne(
      { id },
      {
        $set: { state: 'FAILED', lastError: error, updatedAt: failedAt },
        $unset: { leaseUntil: '' },
      },
    );
  }

  async listRecent(limit = 100): Promise<readonly NotificationDelivery[]> {
    return (
      await this.deliveries
        .find({})
        .sort({ createdAt: -1, id: -1 })
        .limit(Math.max(1, Math.min(limit, 500)))
        .toArray()
    ).map((item) => withoutMongoId<NotificationDelivery>(item));
  }
}
