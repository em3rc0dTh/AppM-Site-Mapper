import type { NotificationRepository } from '@/modules/notification/application/notification-repository';
import type { NotificationDelivery } from '@/modules/notification/domain/entities';

export class MemoryNotificationRepository implements NotificationRepository {
  private readonly deliveries = new Map<string, NotificationDelivery>();

  async enqueue(deliveries: readonly NotificationDelivery[]): Promise<void> {
    for (const delivery of deliveries) {
      if (!this.deliveries.has(delivery.id)) this.deliveries.set(delivery.id, delivery);
    }
  }

  async claimDue(
    now: string,
    limit: number,
    leaseUntil: string,
  ): Promise<readonly NotificationDelivery[]> {
    const claimed: NotificationDelivery[] = [];
    const candidates = [...this.deliveries.values()]
      .filter(
        (item) =>
          ((item.state === 'PENDING' || item.state === 'RETRYING') &&
            item.nextAttemptAt <= now &&
            (!item.leaseUntil || item.leaseUntil <= now)) ||
          (item.state === 'DISPATCHING' &&
            Boolean(item.leaseUntil) &&
            item.leaseUntil! <= now),
      )
      .sort((a, b) => a.nextAttemptAt.localeCompare(b.nextAttemptAt) || a.id.localeCompare(b.id));

    for (const item of candidates.slice(0, Math.max(1, limit))) {
      const next: NotificationDelivery = {
        ...item,
        state: 'DISPATCHING',
        attempt: item.attempt + 1,
        leaseUntil,
        updatedAt: now,
      };
      this.deliveries.set(item.id, next);
      claimed.push(next);
    }
    return claimed;
  }

  async markDelivered(id: string, deliveredAt: string): Promise<void> {
    const item = this.deliveries.get(id);
    if (!item) return;
    const { leaseUntil: _lease, lastError: _error, ...rest } = item;
    this.deliveries.set(id, {
      ...rest,
      state: 'DELIVERED',
      deliveredAt,
      updatedAt: deliveredAt,
    });
  }

  async markRetry(
    id: string,
    nextAttemptAt: string,
    error: { readonly code: string; readonly message: string },
  ): Promise<void> {
    const item = this.deliveries.get(id);
    if (!item) return;
    const { leaseUntil: _lease, ...rest } = item;
    this.deliveries.set(id, {
      ...rest,
      state: 'RETRYING',
      nextAttemptAt,
      updatedAt: new Date().toISOString(),
      lastError: error,
    });
  }

  async markFailed(
    id: string,
    failedAt: string,
    error: { readonly code: string; readonly message: string },
  ): Promise<void> {
    const item = this.deliveries.get(id);
    if (!item) return;
    const { leaseUntil: _lease, ...rest } = item;
    this.deliveries.set(id, {
      ...rest,
      state: 'FAILED',
      updatedAt: failedAt,
      lastError: error,
    });
  }

  async listRecent(limit = 100): Promise<readonly NotificationDelivery[]> {
    return [...this.deliveries.values()]
      .sort((a, b) => b.createdAt.localeCompare(a.createdAt) || b.id.localeCompare(a.id))
      .slice(0, Math.max(1, Math.min(limit, 500)));
  }
}
