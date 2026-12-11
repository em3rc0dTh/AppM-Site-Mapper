import type { EquipmentPresentation, EquipmentType } from './entities';

export const DEFAULT_EQUIPMENT_PRESENTATION: EquipmentPresentation = {
  direction: 'ROW',
  maxPerLine: null,
  childrenVisibility: 'AUTO',
};

const PRESENTATION_CONTAINER_TYPES = new Set<EquipmentType>([
  'CHASSIS',
  'SHELF',
  'SUB_SHELF',
  'FRAME',
  'PANEL',
  'POWER_SUPPLY',
  'CONTROLLER_BOARD',
  'NETWORK_BOARD',
  'CUSTOM',
]);

export function equipmentTypeSupportsPresentationLayout(type: EquipmentType): boolean {
  return PRESENTATION_CONTAINER_TYPES.has(type);
}

export function canonicalEquipmentPresentation(
  type: EquipmentType,
  requested?: EquipmentPresentation,
): EquipmentPresentation {
  if (!equipmentTypeSupportsPresentationLayout(type)) {
    return { ...DEFAULT_EQUIPMENT_PRESENTATION };
  }
  return requested ? { ...requested } : { ...DEFAULT_EQUIPMENT_PRESENTATION };
}
