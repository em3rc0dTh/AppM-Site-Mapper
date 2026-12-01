import { describe, expect, it } from 'vitest';

import { TelemetryHub } from '@/modules/telemetry/application/telemetry-hub';
import { TelemetryService } from '@/modules/telemetry/application/telemetry-service';
import { MemoryTelemetryBindingRepository } from '@/modules/telemetry/infrastructure/memory-telemetry-binding-repository';
import type { TelemetryBinding } from '@/modules/telemetry/domain/entities';
import { TopologyService } from '@/modules/topology/application/topology-service';
import type { DeviceNode } from '@/modules/topology/domain/entities';
import { MemoryTopologyRepository } from '@/modules/topology/infrastructure/memory-topology-repository';

const stamp = '2026-12-01T12:00:00.000Z';

function binding(
  id: string,
  sourceIdentity: string,
  targetId: string,
  sourcePointId?: string,
  metric = 'SOURCE',
): TelemetryBinding {
  return {
    id,
    protocol: 'MQTT',
    sourceIdentity,
    ...(sourcePointId ? { sourcePointId } : {}),
    metric,
    targetType: 'EQUIPMENT',
    targetId,
    lifecycle: 'ACTIVE',
    createdAt: stamp,
    updatedAt: stamp,
  };
}

describe('CAL-01 telemetry runtime', () => {
  it('calibrates current before derived power while preserving RAW on the breaker sample', async () => {
    const owner: DeviceNode = {
      id: 'device-1',
      parentId: 'rack',
      name: 'QDF2',
      kind: 'DEVICE',
      pinned: false,
      deviceType: 'CUSTOM',
      rootEquipmentIds: [],
      lifecycle: 'ACTIVE',
      createdAt: stamp,
      updatedAt: stamp,
    };
    const repository = new MemoryTopologyRepository([owner]);
    const topology = new TopologyService(repository);

    const chassis = await topology.create({
      kind: 'EQUIPMENT',
      parentId: owner.id,
      name: 'Chassis',
      equipmentType: 'CHASSIS',
      childMode: 'POSITIONAL',
      childCapacity: 1,
    });
    if (!chassis.ok || chassis.value.kind !== 'EQUIPMENT') throw new Error('Expected chassis');

    const panel = await topology.create({
      kind: 'EQUIPMENT',
      parentId: chassis.value.id,
      parentSlotIndex: 0,
      name: 'A1',
      equipmentType: 'PANEL',
      childMode: 'POSITIONAL',
      childCapacity: 1,
    });
    if (!panel.ok || panel.value.kind !== 'EQUIPMENT') throw new Error('Expected panel');

    const created = await topology.create({
      kind: 'EQUIPMENT',
      parentId: panel.value.id,
      parentSlotIndex: 0,
      name: 'A1-01',
      equipmentType: 'CIRCUIT_BREAKER',
    });
    if (!created.ok || created.value.kind !== 'EQUIPMENT') throw new Error('Expected breaker');
    const calibrated = await topology.configureEquipment(created.value.id, {
      currentAdjustmentPercent: 10,
    });
    if (!calibrated.ok || calibrated.value.kind !== 'EQUIPMENT') {
      throw new Error('Expected calibration');
    }

    const source = 'EMU-CAL-01';
    const bindings = new MemoryTelemetryBindingRepository([
      binding('panel-source', source, panel.value.id),
      binding('breaker-v', source, created.value.id, '0_1_1', 'VOLTAGE'),
      binding('breaker-i', source, created.value.id, '0_1_1', 'CURRENT'),
    ]);
    const service = new TelemetryService(
      repository,
      new TelemetryHub(10),
      { topicPrefix: 'data/dev/', maxPayloadBytes: 8192 },
      {},
      bindings,
    );

    const result = await service.ingest(
      'data/dev/' + source,
      new TextEncoder().encode(
        JSON.stringify({
          method: 'update',
          sn: source,
          timestamp: Date.parse(stamp) / 1000,
          reported: {
            '0_1_1': { state: 'ONLINE', U1: '10', I1: '8' },
          },
        }),
      ),
      stamp,
    );
    expect(result.ok).toBe(true);

    const latest = service.latest(created.value.id);
    expect(latest?.reported.currentA).toMatchObject({
      value: 8.8,
      rawValue: 8,
      calibrationFactor: 1.1,
      calibrationVersion: 'CAL-001',
    });
    const power = latest?.reported.powerW as { value?: number } | undefined;
    expect(power?.value).toBeCloseTo(88, 10);

    const panelRaw = service.latest(panel.value.id)?.reported['0_1_1'] as
      | { I1?: string }
      | undefined;
    expect(panelRaw?.I1).toBe('8');
  });
});
