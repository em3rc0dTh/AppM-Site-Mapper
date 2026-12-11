import { describe, expect, it } from 'vitest';

import { InventoryService } from '@/modules/inventory/application/inventory-service';
import type { DeviceNode, EquipmentNode } from '@/modules/topology/domain/entities';
import { MemoryTopologyRepository } from '@/modules/topology/infrastructure/memory-topology-repository';
import { isChassisPinTarget } from '@/modules/workspace/domain/pinning';

const timestamp = '2026-12-11T00:00:00.000Z';

const device: DeviceNode = {
  id: 'bdfb',
  parentId: 'rack',
  name: 'BDFB',
  kind: 'DEVICE',
  pinned: false,
  deviceType: 'BDFB',
  rootEquipmentIds: ['chassis'],
  lifecycle: 'ACTIVE',
  createdAt: timestamp,
  updatedAt: timestamp,
};

function equipment(
  id: string,
  equipmentType: EquipmentNode['equipmentType'],
  parentEquipmentId: string | null,
): EquipmentNode {
  return {
    id,
    parentId: parentEquipmentId ?? device.id,
    deviceId: device.id,
    name: id,
    kind: 'EQUIPMENT',
    equipmentType,
    parentEquipmentId,
    childMode: equipmentType === 'PANEL' ? 'POSITIONAL' : 'DYNAMIC',
    children: [],
    accessPorts: [],
    pinned: false,
    lifecycle: 'ACTIVE',
    createdAt: timestamp,
    updatedAt: timestamp,
  };
}

describe('chassis-only pinning', () => {
  it('recognizes only active chassis equipment as a valid pin target', () => {
    expect(isChassisPinTarget(equipment('chassis', 'CHASSIS', null))).toBe(true);
    expect(isChassisPinTarget(equipment('shelf', 'SHELF', 'chassis'))).toBe(false);
    expect(isChassisPinTarget(equipment('frame', 'FRAME', 'shelf'))).toBe(false);
    expect(isChassisPinTarget(equipment('panel', 'PANEL', 'frame'))).toBe(false);
    expect(isChassisPinTarget(equipment('breaker', 'CIRCUIT_BREAKER', 'panel'))).toBe(false);
    expect(isChassisPinTarget(device)).toBe(false);
  });

  it('allows persistent pinning only for chassis', async () => {
    const chassis = equipment('chassis', 'CHASSIS', null);
    const shelf = equipment('shelf', 'SHELF', 'chassis');
    const frame = equipment('frame', 'FRAME', 'shelf');
    const panel = equipment('panel', 'PANEL', 'frame');
    const breaker = equipment('breaker', 'CIRCUIT_BREAKER', 'panel');
    const repository = new MemoryTopologyRepository([
      device,
      chassis,
      shelf,
      frame,
      panel,
      breaker,
    ]);
    const service = new InventoryService(repository);

    const chassisResult = await service.setPinned(chassis.id, true);
    expect(chassisResult.ok).toBe(true);
    const storedChassis = await repository.getById(chassis.id);
    expect(storedChassis?.kind === 'EQUIPMENT' ? storedChassis.pinned : null).toBe(true);

    for (const id of [device.id, shelf.id, frame.id, panel.id, breaker.id]) {
      const result = await service.setPinned(id, true);
      expect(result).toEqual({ ok: false, error: 'PIN_TARGET_NOT_ALLOWED' });
      const stored = await repository.getById(id);
      expect(
        stored && (stored.kind === 'DEVICE' || stored.kind === 'EQUIPMENT') ? stored.pinned : null,
      ).toBe(false);
    }

    const legacyShelf = { ...shelf, pinned: true };
    const cleanupRepository = new MemoryTopologyRepository([device, chassis, legacyShelf]);
    const cleanup = await new InventoryService(cleanupRepository).setPinned(legacyShelf.id, false);
    expect(cleanup.ok).toBe(true);
    const cleanedShelf = await cleanupRepository.getById(legacyShelf.id);
    expect(cleanedShelf?.kind === 'EQUIPMENT' ? cleanedShelf.pinned : null).toBe(false);
  });
});
