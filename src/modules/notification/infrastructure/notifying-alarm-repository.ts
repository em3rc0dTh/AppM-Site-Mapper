import type {
  AlarmHistoryQuery,
  AlarmHistoryPage,
} from '@/modules/alarm/application/alarm-history';
import type { AlarmRepository } from '@/modules/alarm/application/alarm-repository';
import type { AlarmOccurrence, AlarmTransition } from '@/modules/alarm/domain/entities';
import { getNotificationRuntime } from '@/modules/notification/infrastructure/notification-runtime';
import { logger } from '@/shared/infrastructure/logger';

export type AlarmTransitionPublisher = (
  occurrence: AlarmOccurrence,
  transition: AlarmTransition,
) => Promise<void>;

async function runtimePublisher(
  occurrence: AlarmOccurrence,
  transition: AlarmTransition,
): Promise<void> {
  await (await getNotificationRuntime()).publishTransition(occurrence, transition);
}

export class NotifyingAlarmRepository implements AlarmRepository {
  constructor(
    private readonly inner: AlarmRepository,
    private readonly publish: AlarmTransitionPublisher = runtimePublisher,
  ) {}

  getOccurrence(id: string): Promise<AlarmOccurrence | null> {
    return this.inner.getOccurrence(id);
  }
  getActiveByCorrelationKey(correlationKey: string): Promise<AlarmOccurrence | null> {
    return this.inner.getActiveByCorrelationKey(correlationKey);
  }
  getLatestByCorrelationKey(correlationKey: string): Promise<AlarmOccurrence | null> {
    return this.inner.getLatestByCorrelationKey(correlationKey);
  }
  listActive(): Promise<readonly AlarmOccurrence[]> {
    return this.inner.listActive();
  }
  listResolved(limit?: number): Promise<readonly AlarmOccurrence[]> {
    return this.inner.listResolved(limit);
  }
  listHistory(query: AlarmHistoryQuery): Promise<AlarmHistoryPage> {
    return this.inner.listHistory(query);
  }
  insertOccurrence(occurrence: AlarmOccurrence): Promise<void> {
    return this.inner.insertOccurrence(occurrence);
  }
  replaceOccurrence(occurrence: AlarmOccurrence): Promise<void> {
    return this.inner.replaceOccurrence(occurrence);
  }

  async insertTransition(transition: AlarmTransition): Promise<void> {
    await this.inner.insertTransition(transition);
    const occurrence = await this.inner.getOccurrence(transition.alarmOccurrenceId);
    if (!occurrence) return;
    try {
      await this.publish(occurrence, transition);
    } catch (error) {
      logger.warn('notification.alarm_transition_enqueue_failed', {
        alarmOccurrenceId: transition.alarmOccurrenceId,
        transitionId: transition.id,
        reason: error instanceof Error ? error.message : 'unknown',
      });
    }
  }

  listTransitions(occurrenceId: string): Promise<readonly AlarmTransition[]> {
    return this.inner.listTransitions(occurrenceId);
  }
}

export function withAlarmNotifications(repository: AlarmRepository): AlarmRepository {
  return process.env.NOTIFICATIONS_ENABLED === 'true'
    ? new NotifyingAlarmRepository(repository)
    : repository;
}
