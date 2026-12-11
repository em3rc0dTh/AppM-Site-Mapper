import { isOperationallyVisible } from '@/modules/topology/application/equipment-visibility';
import type { TopologyRepository } from '@/modules/topology/application/topology-repository';
import type { DeviceNode, EquipmentNode, TopologyNode } from '@/modules/topology/domain/entities';
import { nowIso } from '@/shared/domain/entity';
import { failure, success, type Result } from '@/shared/domain/result';
import { isChassisPinTarget } from '@/modules/workspace/domain/pinning';

export type InventoryItem = DeviceNode | EquipmentNode;
export type InventoryError =
  | 'LAYOUT_CONFLICT'
  | 'ATOMIC_LAYOUT_STORAGE_REQUIRED'
  | 'RACK_NOT_FOUND'
  | 'NOT_A_CONTAINER_RACK'
  | 'ITEM_NOT_FOUND'
  | 'NOT_INVENTORY_ITEM'
  | 'PIN_TARGET_NOT_ALLOWED';

export class InventoryService {
  constructor(private readonly repository: TopologyRepository) {}

  async listRackInventory(
    rackId: string,
  ): Promise<Result<readonly EquipmentNode[], InventoryError>> {
    const rack = await this.repository.getById(rackId);

    if (!rack) return failure('RACK_NOT_FOUND');
    if (rack.kind !== 'CONTAINER_RACK') return failure('NOT_A_CONTAINER_RACK');

    const [devices, equipment] = await Promise.all([
      this.repository.listByKind('DEVICE'),
      this.repository.listByKind('EQUIPMENT'),
    ]);

    const rackDeviceIds = new Set(
      devices
        .filter(
          (node): node is DeviceNode =>
            node.kind === 'DEVICE' && node.lifecycle === 'ACTIVE' && node.parentId === rack.id,
        )
        .map((node) => node.id),
    );

    return success(
      equipment.filter(
        (node): node is EquipmentNode =>
          node.kind === 'EQUIPMENT' &&
          node.lifecycle === 'ACTIVE' &&
          isOperationallyVisible(node) &&
          ((node.parentEquipmentId === null && rackDeviceIds.has(node.deviceId)) ||
            node.rackPlacement?.rackId === rack.id),
      ),
    );
  }

  async getInventoryItem(id: string): Promise<InventoryItem | null> {
    const node: TopologyNode | null = await this.repository.getById(id);
    return node &&
      isOperationallyVisible(node) &&
      (node.kind === 'DEVICE' || node.kind === 'EQUIPMENT')
      ? node
      : null;
  }

  async setPinned(id: string, pinned: boolean): Promise<Result<InventoryItem, InventoryError>> {
    const node = await this.repository.getById(id);

    if (!node) return failure('ITEM_NOT_FOUND');
    if (node.kind !== 'DEVICE' && node.kind !== 'EQUIPMENT') {
      return failure('NOT_INVENTORY_ITEM');
    }
    if (pinned && !isChassisPinTarget(node)) return failure('PIN_TARGET_NOT_ALLOWED');

    const updated: InventoryItem = { ...node, pinned, updatedAt: nowIso() };
    if (!this.repository.commitLayout) return failure('ATOMIC_LAYOUT_STORAGE_REQUIRED');
    if (!(await this.repository.commitLayout([node], [updated]))) return failure('LAYOUT_CONFLICT');
    return success((await this.repository.getById(updated.id)) as InventoryItem);
  }
}
