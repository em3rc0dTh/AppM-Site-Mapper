import { describe, expect, it } from 'vitest';

import type { NotificationDelivery } from '@/modules/notification/domain/entities';
import { encodeSnmpV2TrapPacket } from '@/modules/notification/infrastructure/connectors/snmp-v2c-connector';

describe('SNMP notification encoder', () => {
  it('encodes v2c trap with configured community and alarm identifiers', () => {
    const delivery: NotificationDelivery = {
      id: 'delivery-1',
      eventId: 'event-1',
      connectorId: 'snmp',
      connectorType: 'SNMP_V2C',
      event: {
        id: 'event-1',
        alarmId: 'alarm-1',
        eventType: 'alarm.raised',
        severity: 'CRITICAL',
        alarmCode: 'OVERCURRENT',
        message: 'Overcurrent',
        source: { id: 'breaker-1', name: 'B3', type: 'EQUIPMENT' },
        occurredAt: '2026-12-11T15:00:00.000Z',
      },
      state: 'PENDING',
      attempt: 0,
      nextAttemptAt: '2026-12-11T15:00:00.000Z',
      createdAt: '2026-12-11T15:00:00.000Z',
      updatedAt: '2026-12-11T15:00:00.000Z',
    };

    const packet = encodeSnmpV2TrapPacket(
      delivery,
      'private-test',
      '1.3.6.1.4.1.99999.1.0.1',
      '1.3.6.1.4.1.99999.1.1',
    );

    expect(packet[0]).toBe(0x30);
    expect(packet.includes(Buffer.from('private-test'))).toBe(true);
    expect(packet.includes(Buffer.from('alarm-1'))).toBe(true);
    expect(packet.includes(Buffer.from('OVERCURRENT'))).toBe(true);
  });
});
