import { describe, expect, it } from 'vitest';

import { TopologyService } from '@/modules/topology/application/topology-service';
import { MemoryTopologyRepository } from '@/modules/topology/infrastructure/memory-topology-repository';
import type { DeviceNode, EquipmentNode } from '@/modules/topology/domain/entities';

const stamp = '2026-12-01T12:00:00.000Z';

const owner: DeviceNode = {
  id: 'device-1',
  parentId: 'rack-1',
  name: 'BDFB',
  kind: 'DEVICE',
  pinned: false,
  deviceType: 'BDFB',
  rootEquipmentIds: ['breaker-1'],
  lifecycle: 'ACTIVE',
  createdAt: stamp,
  updatedAt: stamp,
};

const breaker: EquipmentNode = {
  id: 'breaker-1',
  parentId: owner.id,
  deviceId: owner.id,
  name: 'QDF2/P7/A',
  kind: 'EQUIPMENT',
  equipmentType: 'CIRCUIT_BREAKER',
  parentEquipmentId: null,
  childMode: 'DYNAMIC',
  children: [],
  accessPorts: [],
  pinned: false,
  lifecycle: 'ACTIVE',
  createdAt: stamp,
  updatedAt: stamp,
};

describe('versioned breaker calibration', () => {
  it('creates CAL-001, supersedes it with CAL-002 and does not duplicate unchanged factors', async () => {
    const service = new TopologyService(new MemoryTopologyRepository([owner, breaker]));

    const first = await service.configureEquipment(breaker.id, {
      currentAdjustmentPercent: 2.79,
    });
    expect(first.ok).toBe(true);
    if (!first.ok || first.value.kind !== 'EQUIPMENT') return;
    expect(first.value.currentCalibration?.versions).toHaveLength(1);
    expect(first.value.currentCalibration?.versions[0]).toMatchObject({
      version: 'CAL-001',
      factor: 1.0279,
      status: 'ACTIVE',
    });

    const second = await service.configureEquipment(breaker.id, {
      currentAdjustmentPercent: 1.5,
    });
    expect(second.ok).toBe(true);
    if (!second.ok || second.value.kind !== 'EQUIPMENT') return;
    expect(second.value.currentCalibration?.versions).toHaveLength(2);
    expect(second.value.currentCalibration?.versions[0]).toMatchObject({
      version: 'CAL-001',
      factor: 1.0279,
      status: 'SUPERSEDED',
    });
    expect(second.value.currentCalibration?.versions[0]?.validTo).toBeTruthy();
    expect(second.value.currentCalibration?.versions[1]).toMatchObject({
      version: 'CAL-002',
      factor: 1.015,
      status: 'ACTIVE',
    });

    const unchanged = await service.configureEquipment(breaker.id, {
      currentAdjustmentPercent: 1.5,
    });
    expect(unchanged.ok).toBe(true);
    if (unchanged.ok && unchanged.value.kind === 'EQUIPMENT') {
      expect(unchanged.value.currentCalibration?.versions).toHaveLength(2);
    }
  });

  it('rejects calibration on non-breaker Equipment', async () => {
    const panel: EquipmentNode = { ...breaker, id: 'panel-1', equipmentType: 'PANEL' };
    const service = new TopologyService(new MemoryTopologyRepository([owner, panel]));
    await expect(
      service.configureEquipment(panel.id, { currentAdjustmentPercent: 5 }),
    ).resolves.toEqual({ ok: false, error: 'INVALID_CURRENT_CALIBRATION' });
  });
});
