import { describe, expect, it } from 'vitest';

import type {
  NotificationConnector,
  NotificationDeliveryResult,
} from '@/modules/notification/application/notification-connector';
import { NotificationDispatcher } from '@/modules/notification/application/notification-service';
import type { AlarmOccurrence, AlarmTransition } from '@/modules/alarm/domain/entities';
import type { NotificationDelivery } from '@/modules/notification/domain/entities';
import { MemoryNotificationRepository } from '@/modules/notification/infrastructure/memory-notification-repository';
import type { NotificationRuntimeConfig } from '@/modules/notification/infrastructure/notification-config';

const occurrence: AlarmOccurrence = {
  id: 'alarm-1',
  alarmCode: 'OVERCURRENT',
  family: 'ELECTRICAL',
  name: 'Overcurrent',
  targetType: 'EQUIPMENT',
  targetId: 'breaker-1',
  targetPathSnapshot: [
    { id: 'site-1', name: 'SITE A', kind: 'SITE', href: '/site/site-1' },
    { id: 'breaker-1', name: 'B3', kind: 'EQUIPMENT', href: '/equipment/breaker-1' },
  ],
  sourceContext: 'mqtt:test',
  openedAt: '2026-12-11T15:00:00.000Z',
  lastObservedAt: '2026-12-11T15:00:00.000Z',
  lifecycle: 'ACTIVE',
  severity: 'CRITICAL',
  acknowledgement: 'UNACKNOWLEDGED',
  correlationKey: 'breaker-1|OVERCURRENT|mqtt:test',
  ruleVersion: '1',
  evidenceRefs: [
    {
      id: 'e1',
      kind: 'MQTT',
      metric: 'CURRENT',
      value: 48.7,
      unit: 'A',
      assertThreshold: 45,
      observedAt: '2026-12-11T15:00:00.000Z',
    },
  ],
  createdAt: '2026-12-11T15:00:00.000Z',
  updatedAt: '2026-12-11T15:00:00.000Z',
};

const transition: AlarmTransition = {
  id: 'transition-1',
  alarmOccurrenceId: 'alarm-1',
  fromState: 'CLEAR',
  toState: 'ACTIVE',
  occurredAt: '2026-12-11T15:00:00.000Z',
  reason: 'CONDITION_ASSERTED',
  evidenceRefs: ['e1'],
};

class FakeConnector implements NotificationConnector {
  readonly type = 'WEBHOOK' as const;
  calls = 0;

  constructor(
    readonly id: string,
    private readonly responses: readonly NotificationDeliveryResult[],
  ) {}

  async send(_delivery: NotificationDelivery): Promise<NotificationDeliveryResult> {
    const response = this.responses[Math.min(this.calls, this.responses.length - 1)]!;
    this.calls += 1;
    return response;
  }
}

function config(): NotificationRuntimeConfig {
  return {
    enabled: true,
    connectors: [
      { id: 'ok', type: 'WEBHOOK', url: 'http://127.0.0.1/ok' },
      { id: 'retry', type: 'WEBHOOK', url: 'http://127.0.0.1/retry' },
    ],
    routes: { CRITICAL: ['ok', 'retry'], WARNING: [], INFO: [] },
    maxAttempts: 3,
    retryDelaysMs: [1_000],
    workerIntervalMs: 5_000,
    batchSize: 20,
  };
}

describe('notification dispatcher', () => {
  it('creates independent deliveries and retries only the failed connector', async () => {
    const repository = new MemoryNotificationRepository();
    const ok = new FakeConnector('ok', [{ status: 'delivered' }]);
    const retry = new FakeConnector('retry', [
      { status: 'temporary_failure', error: { code: 'TEMP', message: 'temporary' } },
      { status: 'delivered' },
    ]);
    const clock = new Date('2026-12-11T15:00:00.000Z');
    const dispatcher = new NotificationDispatcher(
      repository,
      new Map([
        ['ok', ok],
        ['retry', retry],
      ]),
      config(),
      () => clock,
    );

    expect(await dispatcher.publishTransition(occurrence, transition)).toBe(2);
    await dispatcher.processDue(clock);

    let items = await repository.listRecent();
    expect(items.find((item) => item.connectorId === 'ok')?.state).toBe('DELIVERED');
    expect(items.find((item) => item.connectorId === 'retry')?.state).toBe('RETRYING');

    await dispatcher.processDue(new Date(clock.getTime() + 2_000));
    items = await repository.listRecent();
    expect(items.find((item) => item.connectorId === 'retry')?.state).toBe('DELIVERED');
    expect(ok.calls).toBe(1);
    expect(retry.calls).toBe(2);
  });

  it('reclaims a dispatch whose worker lease expired after a crash', async () => {
    const repository = new MemoryNotificationRepository();
    const dispatcher = new NotificationDispatcher(
      repository,
      new Map([['ok', new FakeConnector('ok', [{ status: 'delivered' }])]]),
      {
        ...config(),
        connectors: [{ id: 'ok', type: 'WEBHOOK', url: 'http://127.0.0.1/ok' }],
        routes: { CRITICAL: ['ok'], WARNING: [], INFO: [] },
      },
      () => new Date('2026-12-11T15:00:00.000Z'),
    );

    await dispatcher.publishTransition(occurrence, transition);
    const firstClaim = await repository.claimDue(
      '2026-12-11T15:00:00.000Z',
      1,
      '2026-12-11T15:00:30.000Z',
    );
    expect(firstClaim[0]?.state).toBe('DISPATCHING');
    expect(firstClaim[0]?.attempt).toBe(1);

    const reclaimed = await repository.claimDue(
      '2026-12-11T15:00:31.000Z',
      1,
      '2026-12-11T15:01:01.000Z',
    );
    expect(reclaimed[0]?.id).toBe(firstClaim[0]?.id);
    expect(reclaimed[0]?.attempt).toBe(2);
  });
});
