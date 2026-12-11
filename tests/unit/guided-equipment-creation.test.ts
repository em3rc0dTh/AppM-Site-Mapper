import { describe, expect, it } from 'vitest';

import {
  guidedDefaultEquipmentType,
  guidedEquipmentCreationProfile,
} from '@/components/equipment/guided-equipment-creation';

describe('guided Telcius equipment creation profiles', () => {
  it('keeps circuit breaker creation minimal', () => {
    expect(guidedEquipmentCreationProfile('CIRCUIT_BREAKER')).toEqual({
      childMode: 'DYNAMIC',
      configurableChildMode: false,
      requiresChildCapacity: false,
      supportsTelemetryPrefix: false,
      identityFields: [],
    });
  });

  it('makes panels positional without exposing child mode', () => {
    const panel = guidedEquipmentCreationProfile('PANEL');
    expect(panel.childMode).toBe('POSITIONAL');
    expect(panel.configurableChildMode).toBe(false);
    expect(panel.requiresChildCapacity).toBe(true);
    expect(panel.supportsTelemetryPrefix).toBe(true);
  });

  it('keeps CUSTOM as the advanced escape hatch', () => {
    const custom = guidedEquipmentCreationProfile('CUSTOM');
    expect(custom.configurableChildMode).toBe(true);
    expect(custom.identityFields).toContain('aliases');
    expect(custom.identityFields).toContain('serialNumber');
  });

  it('chooses CUSTOM when allowed and otherwise the first permissible type', () => {
    expect(guidedDefaultEquipmentType(['PANEL', 'CUSTOM'])).toBe('CUSTOM');
    expect(guidedDefaultEquipmentType(['CIRCUIT_BREAKER'])).toBe('CIRCUIT_BREAKER');
  });
});

