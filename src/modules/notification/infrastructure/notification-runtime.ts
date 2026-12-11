import type { AlarmOccurrence, AlarmTransition } from '@/modules/alarm/domain/entities';
import { NotificationDispatcher } from '@/modules/notification/application/notification-service';
import { createConnectorRegistry } from '@/modules/notification/infrastructure/connector-registry';
import { readNotificationConfig } from '@/modules/notification/infrastructure/notification-config';
import { createNotificationRepository } from '@/modules/notification/infrastructure/notification-repository-factory';
import { logger } from '@/shared/infrastructure/logger';
import { getProcessSingleton } from '@/shared/infrastructure/process-singleton';

export interface NotificationRuntime {
  publishTransition(occurrence: AlarmOccurrence, transition: AlarmTransition): Promise<number>;
  processNow(): Promise<number>;
  stop(): void;
  diagnostics(): Promise<{
    readonly enabled: boolean;
    readonly connectors: readonly { id: string; type: string }[];
    readonly recent: readonly {
      id: string;
      eventId: string;
      connectorId: string;
      connectorType: string;
      state: string;
      attempt: number;
      nextAttemptAt: string;
      deliveredAt?: string;
      lastError?: { code: string; message: string };
    }[];
  }>;
}

export async function getNotificationRuntime(): Promise<NotificationRuntime> {
  return getProcessSingleton<Promise<NotificationRuntime>>('notification-runtime', async () => {
    const config = readNotificationConfig();
    const repository = await createNotificationRepository();
    const connectors = createConnectorRegistry(config.connectors);
    const dispatcher = new NotificationDispatcher(repository, connectors, config);
    let timer: ReturnType<typeof setInterval> | undefined;

    const processNow = async () => {
      if (!config.enabled) return 0;
      try {
        return await dispatcher.processDue();
      } catch (error) {
        logger.warn('notification.dispatch_failed', {
          reason: error instanceof Error ? error.message : 'unknown',
        });
        return 0;
      }
    };

    if (config.enabled) {
      timer = setInterval(() => void processNow(), config.workerIntervalMs);
      timer.unref?.();
      void processNow();
      logger.info('notification.runtime.started', {
        connectors: config.connectors.map((item) => item.id),
      });
    }

    return {
      publishTransition: async (occurrence, transition) => {
        if (!config.enabled) return 0;
        const count = await dispatcher.publishTransition(occurrence, transition);
        if (count > 0) void processNow();
        return count;
      },
      processNow,
      stop: () => {
        if (timer) clearInterval(timer);
        timer = undefined;
      },
      diagnostics: async () => ({
        enabled: config.enabled,
        connectors: config.connectors.map((item) => ({ id: item.id, type: item.type })),
        recent: (await repository.listRecent(100)).map((item) => ({
          id: item.id,
          eventId: item.eventId,
          connectorId: item.connectorId,
          connectorType: item.connectorType,
          state: item.state,
          attempt: item.attempt,
          nextAttemptAt: item.nextAttemptAt,
          ...(item.deliveredAt ? { deliveredAt: item.deliveredAt } : {}),
          ...(item.lastError ? { lastError: item.lastError } : {}),
        })),
      }),
    };
  });
}
