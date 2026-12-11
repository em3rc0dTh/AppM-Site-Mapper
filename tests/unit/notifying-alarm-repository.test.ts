import { describe, expect, it } from 'vitest';

import type { AlarmOccurrence, AlarmTransition } from '@/modules/alarm/domain/entities';
import { MemoryAlarmRepository } from '@/modules/alarm/infrastructure/memory-alarm-repository';
import { NotifyingAlarmRepository } from '@/modules/notification/infrastructure/notifying-alarm-repository';

describe('notifying alarm repository', () => {
  it('stores canonical transition before publish and never rolls it back on notification failure', async () => {
    const base = new MemoryAlarmRepository();
    const occurrence: AlarmOccurrence = {
      id: 'alarm-1',
      alarmCode: 'OVERCURRENT',
      family: 'ELECTRICAL',
      name: 'Overcurrent',
      targetType: 'EQUIPMENT',
      targetId: 'breaker-1',
      sourceContext: 'test',
      openedAt: '2026-12-11T15:00:00.000Z',
      lastObservedAt: '2026-12-11T15:00:00.000Z',
      lifecycle: 'ACTIVE',
      severity: 'CRITICAL',
      acknowledgement: 'UNACKNOWLEDGED',
      correlationKey: 'alarm-1',
      ruleVersion: '1',
      evidenceRefs: [],
      createdAt: '2026-12-11T15:00:00.000Z',
      updatedAt: '2026-12-11T15:00:00.000Z',
    };
    const transition: AlarmTransition = {
      id: 'transition-1',
      alarmOccurrenceId: occurrence.id,
      fromState: 'CLEAR',
      toState: 'ACTIVE',
      occurredAt: occurrence.openedAt,
      reason: 'CONDITION_ASSERTED',
      evidenceRefs: [],
    };
    await base.insertOccurrence(occurrence);

    let storedBeforePublish = false;
    const decorated = new NotifyingAlarmRepository(base, async (_alarm, event) => {
      storedBeforePublish = (await base.listTransitions(occurrence.id)).some(
        (item) => item.id === event.id,
      );
      throw new Error('connector unavailable');
    });

    await expect(decorated.insertTransition(transition)).resolves.toBeUndefined();
    expect(storedBeforePublish).toBe(true);
    expect(await base.listTransitions(occurrence.id)).toEqual([transition]);
  });
});
