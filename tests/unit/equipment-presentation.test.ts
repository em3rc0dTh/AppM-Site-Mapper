import { describe, expect, it } from 'vitest';

import {
  DEFAULT_EQUIPMENT_PRESENTATION,
  canonicalEquipmentPresentation,
  equipmentTypeSupportsPresentationLayout,
} from '@/modules/topology/domain/equipment-presentation';

describe('Equipment presentation semantics', () => {
  it('uses ROW + AUTO + AUTO when no layout is supplied', () => {
    expect(canonicalEquipmentPresentation('CHASSIS')).toEqual(DEFAULT_EQUIPMENT_PRESENTATION);
  });

  it('preserves explicit layout for composition-capable equipment', () => {
    expect(
      canonicalEquipmentPresentation('NETWORK_BOARD', {
        direction: 'COLUMN',
        maxPerLine: 4,
        childrenVisibility: 'INLINE',
      }),
    ).toEqual({
      direction: 'COLUMN',
      maxPerLine: 4,
      childrenVisibility: 'INLINE',
    });
  });

  it('normalizes leaf equipment to ROW + AUTO + AUTO even when an API caller sends layout', () => {
    for (const type of ['CIRCUIT_BREAKER', 'FAN', 'POWER_MODULE', 'PLUGGABLE_MODULE'] as const) {
      expect(
        canonicalEquipmentPresentation(type, {
          direction: 'COLUMN',
          maxPerLine: 9,
          childrenVisibility: 'SUMMARY',
        }),
      ).toEqual(DEFAULT_EQUIPMENT_PRESENTATION);
      expect(equipmentTypeSupportsPresentationLayout(type)).toBe(false);
    }
  });
});
