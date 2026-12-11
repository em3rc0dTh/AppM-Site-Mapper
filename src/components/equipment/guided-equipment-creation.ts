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
  readonly supportsPresentationLayout: boolean;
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
        supportsPresentationLayout: false,
        identityFields: [],
      };
    case 'PANEL':
      return {
        childMode: 'POSITIONAL',
        configurableChildMode: false,
        requiresChildCapacity: true,
        supportsTelemetryPrefix: true,
        supportsPresentationLayout: true,
        identityFields: HARDWARE_IDENTITY_WITHOUT_SERIAL,
      };
    case 'FRAME':
      return {
        childMode: 'DYNAMIC',
        configurableChildMode: false,
        requiresChildCapacity: false,
        supportsTelemetryPrefix: false,
        supportsPresentationLayout: true,
        identityFields: HARDWARE_IDENTITY_WITHOUT_SERIAL,
      };
    case 'FAN':
      return {
        childMode: 'DYNAMIC',
        configurableChildMode: false,
        requiresChildCapacity: false,
        supportsTelemetryPrefix: false,
        supportsPresentationLayout: false,
        identityFields: HARDWARE_IDENTITY_WITHOUT_SERIAL,
      };
    case 'CUSTOM':
      return {
        childMode: 'DYNAMIC',
        configurableChildMode: true,
        requiresChildCapacity: false,
        supportsTelemetryPrefix: true,
        supportsPresentationLayout: true,
        identityFields: [...FULL_HARDWARE_IDENTITY, 'aliases'],
      };
    case 'CHASSIS':
    case 'SHELF':
    case 'SUB_SHELF':
      return {
        childMode: 'DYNAMIC',
        configurableChildMode: false,
        requiresChildCapacity: false,
        supportsTelemetryPrefix: false,
        supportsPresentationLayout: true,
        identityFields: FULL_HARDWARE_IDENTITY,
      };
    case 'POWER_SUPPLY':
    case 'CONTROLLER_BOARD':
    case 'NETWORK_BOARD':
      return {
        childMode: 'DYNAMIC',
        configurableChildMode: false,
        requiresChildCapacity: false,
        supportsTelemetryPrefix: false,
        supportsPresentationLayout: true,
        identityFields: FULL_HARDWARE_IDENTITY,
      };
    case 'POWER_MODULE':
    case 'PLUGGABLE_MODULE':
      return {
        childMode: 'DYNAMIC',
        configurableChildMode: false,
        requiresChildCapacity: false,
        supportsTelemetryPrefix: false,
        supportsPresentationLayout: false,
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
