import { describe, expect, it } from 'vitest';

import { serializeTelemetryStoreSample } from '@/modules/telemetry/infrastructure/http-telemetry-store';
import type { TelemetrySample } from '@/modules/telemetry/domain/entities';

describe('CAL-01 telemetry history contract', () => {
  it('persists effective current together with raw value, factor and calibration version', () => {
    const observedAt = '2026-12-01T12:00:00.000Z';
    const sample: TelemetrySample = {
      bindingId: 'panel-source',
      targetId: 'panel-1',
      targetType: 'EQUIPMENT',
      entityId: 'panel-1',
      entityKind: 'EQUIPMENT',
      sourceIdentity: 'AMC16-FDK',
      reported: {},
      receivedAt: observedAt,
      protocol: 'BFDB',
      breakerReadings: [
        {
          deviceId: 'device-1',
          sourceIdentity: 'AMC16-FDK',
          shelfId: 'shelf-1',
          frameId: 'frame-1',
          panelId: 'panel-1',
          panelLabel: 'A1',
          breakerId: 'breaker-1',
          breakerLabel: 'P01',
          rawPointId: '0_1_1',
          position: 1,
          metrics: {
            currentA: {
              value: 9.58,
              rawValue: 9.01,
              calibrationFactor: 1.0638,
              calibrationVersion: 'CAL-001',
              observedAt,
            },
          },
          receivedAt: observedAt,
        },
      ],
    };

    expect(serializeTelemetryStoreSample(sample)?.readings[0]).toMatchObject({
      currentA: 9.58,
      rawCurrentA: 9.01,
      currentCalibrationFactor: 1.0638,
      currentCalibrationVersion: 'CAL-001',
    });
  });
});
