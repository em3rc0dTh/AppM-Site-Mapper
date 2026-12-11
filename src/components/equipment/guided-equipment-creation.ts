import type { EquipmentChildMode, EquipmentType } from '@/modules/topology/domain/entities';

export type GuidedEquipmentIdentityField =
  | 'serialNumber'
  | 'partNumber'
  | 'aliases'
  | 'manufacturer'
  | 'model'
  | 'category';

export interface GuidedEquipmentCreationProfile {
  readonly childMode: EquipmentChildMode;
  readonly configurableChildMode: boolean;
  readonly requiresChildCapacity: boolean;
  readonly supportsTelemetryPrefix: boolean;
  readonly identityFields: readonly GuidedEquipmentIdentityField[];
}

const FULL_HARDWARE_IDENTITY = [
  'serialNumber',
  'partNumber',
  'manufacturer',
  'model',
  'category',
] as const satisfies readonly GuidedEquipmentIdentityField[];

const HARDWARE_IDENTITY_WITHOUT_SERIAL = [
  'partNumber',
  'manufacturer',
  'model',
  'category',
] as const satisfies readonly GuidedEquipmentIdentityField[];

export function guidedEquipmentCreationProfile(
  type: EquipmentType,
): GuidedEquipmentCreationProfile {
  switch (type) {
    case 'CIRCUIT_BREAKER':
      return {
        childMode: 'DYNAMIC',
        configurableChildMode: false,
        requiresChildCapacity: false,
        supportsTelemetryPrefix: false,
        identityFields: [],
      };
    case 'PANEL':
      return {
        childMode: 'POSITIONAL',
        configurableChildMode: false,
        requiresChildCapacity: true,
        supportsTelemetryPrefix: true,
        identityFields: HARDWARE_IDENTITY_WITHOUT_SERIAL,
      };
    case 'FRAME':
    case 'FAN':
      return {
        childMode: 'DYNAMIC',
        configurableChildMode: false,
        requiresChildCapacity: false,
        supportsTelemetryPrefix: false,
        identityFields: HARDWARE_IDENTITY_WITHOUT_SERIAL,
      };
    case 'CUSTOM':
      return {
        childMode: 'DYNAMIC',
        configurableChildMode: true,
        requiresChildCapacity: false,
        supportsTelemetryPrefix: true,
        identityFields: [...FULL_HARDWARE_IDENTITY, 'aliases'],
      };
    case 'CHASSIS':
    case 'SHELF':
    case 'SUB_SHELF':
    case 'POWER_SUPPLY':
    case 'POWER_MODULE':
    case 'CONTROLLER_BOARD':
    case 'NETWORK_BOARD':
    case 'PLUGGABLE_MODULE':
      return {
        childMode: 'DYNAMIC',
        configurableChildMode: false,
        requiresChildCapacity: false,
        supportsTelemetryPrefix: false,
        identityFields: FULL_HARDWARE_IDENTITY,
      };
  }
}

export function guidedDefaultEquipmentType(
  permissibleTypes: readonly EquipmentType[],
): EquipmentType {
  if (permissibleTypes.includes('CUSTOM')) return 'CUSTOM';
  return permissibleTypes[0] ?? 'CUSTOM';
}

