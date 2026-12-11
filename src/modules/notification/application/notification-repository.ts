import type { NotificationDelivery } from '@/modules/notification/domain/entities';

export interface NotificationRepository {
  enqueue(deliveries: readonly NotificationDelivery[]): Promise<void>;
  claimDue(
    now: string,
    limit: number,
    leaseUntil: string,
  ): Promise<readonly NotificationDelivery[]>;
  markDelivered(id: string, deliveredAt: string): Promise<void>;
  markRetry(
    id: string,
    nextAttemptAt: string,
    error: { readonly code: string; readonly message: string },
  ): Promise<void>;
  markFailed(
    id: string,
    failedAt: string,
    error: { readonly code: string; readonly message: string },
  ): Promise<void>;
  listRecent(limit?: number): Promise<readonly NotificationDelivery[]>;
}
