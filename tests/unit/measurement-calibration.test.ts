import { describe, expect, it } from 'vitest';

import {
  activeCurrentCalibration,
  applyCurrentCalibrationToMetric,
} from '@/modules/telemetry/domain/measurement-calibration';
import type { EquipmentNode } from '@/modules/topology/domain/entities';

const stamp = '2026-12-01T12:00:00.000Z';

function breaker(): EquipmentNode {
  return {
    id: 'breaker-1',
    kind: 'EQUIPMENT',
    name: 'P01',
    parentId: 'panel-1',
    deviceId: 'device-1',
    equipmentType: 'CIRCUIT_BREAKER',
    parentEquipmentId: 'panel-1',
    childMode: 'DYNAMIC',
    children: [],
    accessPorts: [],
    pinned: false,
    lifecycle: 'ACTIVE',
    currentCalibration: {
      versions: [
        {
          version: 'CAL-001',
          factor: 1.05,
          validFrom: '2026-11-01T00:00:00.000Z',
          validTo: '2026-12-01T00:00:00.000Z',
          status: 'SUPERSEDED',
        },
        {
          version: 'CAL-002',
          factor: 1.1,
          validFrom: '2026-12-01T00:00:00.000Z',
          status: 'ACTIVE',
        },
      ],
    },
    createdAt: stamp,
    updatedAt: stamp,
  };
}

describe('measurement current calibration', () => {
  it('uses the single ACTIVE version and never compounds an already calibrated metric', () => {
    const calibration = activeCurrentCalibration(breaker());
    expect(calibration).toMatchObject({ version: 'CAL-002', factor: 1.1 });

    const first = applyCurrentCalibrationToMetric(
      { value: 8, observedAt: stamp, origin: 'SOURCE' },
      calibration,
    );
    expect(first).toMatchObject({
      value: 8.8,
      rawValue: 8,
      calibrationFactor: 1.1,
      calibrationVersion: 'CAL-002',
    });

    const second = applyCurrentCalibrationToMetric(first, calibration);
    expect(second?.value).toBeCloseTo(8.8, 10);
    expect(second?.rawValue).toBe(8);
  });

  it('fails closed when the Equipment has more than one ACTIVE calibration', () => {
    const invalid = breaker();
    const versions = invalid.currentCalibration?.versions ?? [];
    const duplicated: EquipmentNode = {
      ...invalid,
      currentCalibration: {
        versions: [
          ...versions,
          {
            version: 'CAL-003',
            factor: 1.2,
            validFrom: stamp,
            status: 'ACTIVE',
          },
        ],
      },
    };
    expect(activeCurrentCalibration(duplicated)).toBeNull();
  });
});
