import type { EquipmentNode, TopologyNode } from '@/modules/topology/domain/entities';

export function isChassisPinTarget(node: TopologyNode | null | undefined): node is EquipmentNode {
  return Boolean(
    node &&
      node.kind === 'EQUIPMENT' &&
      node.lifecycle === 'ACTIVE' &&
      node.equipmentType === 'CHASSIS',
  );
}
