import { describe, expect, it } from 'vitest';

import {
  guidedDefaultEquipmentType,
  guidedEquipmentCreationProfile,
} from '@/components/equipment/guided-equipment-creation';
import { EQUIPMENT_TYPES } from '@/modules/topology/domain/type-parsers';
import { equipmentTypeSupportsPresentationLayout } from '@/modules/topology/domain/equipment-presentation';

describe('guided Telxius equipment creation profiles', () => {
  it('keeps circuit breaker creation minimal', () => {
    expect(guidedEquipmentCreationProfile('CIRCUIT_BREAKER')).toEqual({
      childMode: 'DYNAMIC',
      configurableChildMode: false,
      requiresChildCapacity: false,
      supportsTelemetryPrefix: false,
      supportsPresentationLayout: false,
      identityFields: [],
    });
  });

  it('makes panels positional without exposing child mode', () => {
    const panel = guidedEquipmentCreationProfile('PANEL');
    expect(panel.childMode).toBe('POSITIONAL');
    expect(panel.configurableChildMode).toBe(false);
    expect(panel.requiresChildCapacity).toBe(true);
    expect(panel.supportsTelemetryPrefix).toBe(true);
    expect(panel.supportsPresentationLayout).toBe(true);
  });

  it('keeps CUSTOM as the advanced escape hatch', () => {
    const custom = guidedEquipmentCreationProfile('CUSTOM');
    expect(custom.configurableChildMode).toBe(true);
    expect(custom.supportsPresentationLayout).toBe(true);
    expect(custom.identityFields).toContain('aliases');
    expect(custom.identityFields).toContain('serialNumber');
  });

  it('keeps guided layout capability aligned with the topology domain', () => {
    for (const type of EQUIPMENT_TYPES) {
      expect(guidedEquipmentCreationProfile(type).supportsPresentationLayout).toBe(
        equipmentTypeSupportsPresentationLayout(type),
      );
    }
  });

  it('treats electrical/mechanical leaves as non-layout equipment', () => {
    for (const type of ['CIRCUIT_BREAKER', 'FAN', 'POWER_MODULE', 'PLUGGABLE_MODULE'] as const) {
      expect(guidedEquipmentCreationProfile(type).supportsPresentationLayout).toBe(false);
    }
  });

  it('keeps composition-capable boards and power supplies configurable', () => {
    for (const type of ['NETWORK_BOARD', 'CONTROLLER_BOARD', 'POWER_SUPPLY'] as const) {
      expect(guidedEquipmentCreationProfile(type).supportsPresentationLayout).toBe(true);
    }
  });

  it('chooses CUSTOM when allowed and otherwise the first permissible type', () => {
    expect(guidedDefaultEquipmentType(['PANEL', 'CUSTOM'])).toBe('CUSTOM');
    expect(guidedDefaultEquipmentType(['CIRCUIT_BREAKER'])).toBe('CIRCUIT_BREAKER');
  });
});
