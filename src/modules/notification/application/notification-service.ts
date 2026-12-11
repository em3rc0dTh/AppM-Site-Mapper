import type { AlarmOccurrence, AlarmTransition } from '@/modules/alarm/domain/entities';
import type { NotificationConnector } from '@/modules/notification/application/notification-connector';
import type { NotificationRepository } from '@/modules/notification/application/notification-repository';
import {
  alarmNotificationEventFromTransition,
  type NotificationDelivery,
} from '@/modules/notification/domain/entities';
import {
  connectorAcceptsEvent,
  type NotificationRuntimeConfig,
} from '@/modules/notification/infrastructure/notification-config';

function deliveryError(code: string, message: string) {
  return { code, message: message.slice(0, 240) } as const;
}

export class NotificationDispatcher {
  private processing: Promise<number> | null = null;

  constructor(
    private readonly repository: NotificationRepository,
    private readonly connectors: ReadonlyMap<string, NotificationConnector>,
    private readonly config: NotificationRuntimeConfig,
    private readonly now: () => Date = () => new Date(),
  ) {}

  async publishTransition(
    occurrence: AlarmOccurrence,
    transition: AlarmTransition,
  ): Promise<number> {
    const event = alarmNotificationEventFromTransition(occurrence, transition);
    if (!event) return 0;

    const configuredById = new Map(this.config.connectors.map((item) => [item.id, item]));
    const connectorIds = this.config.routes[event.severity].filter((connectorId) => {
      const connector = configuredById.get(connectorId);
      return connector ? connectorAcceptsEvent(connector, event.eventType) : false;
    });
    if (!connectorIds.length) return 0;

    const now = this.now().toISOString();
    const deliveries: NotificationDelivery[] = connectorIds.map((connectorId) => {
      const connector = this.connectors.get(connectorId);
      if (!connector) throw new Error('NOTIFICATION_CONNECTOR_NOT_REGISTERED:' + connectorId);
      return {
        id: event.id + ':' + connectorId,
        eventId: event.id,
        connectorId,
        connectorType: connector.type,
        event,
        state: 'PENDING',
        attempt: 0,
        nextAttemptAt: now,
        createdAt: now,
        updatedAt: now,
      };
    });

    await this.repository.enqueue(deliveries);
    return deliveries.length;
  }

  processDue(now = this.now()): Promise<number> {
    if (this.processing) return this.processing;
    this.processing = this.processDueInternal(now).finally(() => {
      this.processing = null;
    });
    return this.processing;
  }

  private async processDueInternal(now: Date): Promise<number> {
    const deliveries = await this.repository.claimDue(
      now.toISOString(),
      this.config.batchSize,
      new Date(now.getTime() + 30_000).toISOString(),
    );
    for (const delivery of deliveries) await this.processDelivery(delivery, now);
    return deliveries.length;
  }

  private async processDelivery(delivery: NotificationDelivery, now: Date): Promise<void> {
    const connector = this.connectors.get(delivery.connectorId);
    if (!connector) {
      await this.repository.markFailed(
        delivery.id,
        now.toISOString(),
        deliveryError('CONNECTOR_NOT_FOUND', 'Configured connector no longer exists.'),
      );
      return;
    }

    let result;
    try {
      result = await connector.send(delivery);
    } catch (error) {
      result = {
        status: 'temporary_failure' as const,
        error: deliveryError(
          'CONNECTOR_UNHANDLED_ERROR',
          error instanceof Error ? error.message : 'Connector failed.',
        ),
      };
    }

    if (result.status === 'delivered') {
      await this.repository.markDelivered(delivery.id, now.toISOString());
      return;
    }

    const error =
      result.error ?? deliveryError('CONNECTOR_FAILED', 'Connector did not provide a reason.');
    if (result.status === 'permanent_failure' || delivery.attempt >= this.config.maxAttempts) {
      await this.repository.markFailed(delivery.id, now.toISOString(), error);
      return;
    }

    const delay =
      this.config.retryDelaysMs[
        Math.min(Math.max(0, delivery.attempt - 1), this.config.retryDelaysMs.length - 1)
      ] ?? 10_000;
    await this.repository.markRetry(
      delivery.id,
      new Date(now.getTime() + delay).toISOString(),
      error,
    );
  }
}
