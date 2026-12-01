import { describe, expect, it } from 'vitest';

import { renderWithIntl } from '../helpers/render-with-intl';
import { EquipmentContractViews } from '@/components/equipment/equipment-contract-views';
import type { CompositionBreakerTelemetry } from '@/modules/telemetry/domain/composition-breaker-telemetry';
import type { EquipmentNode } from '@/modules/topology/domain/entities';

const stamp = '2026-12-01T12:00:00.000Z';

function node(
  id: string,
  equipmentType: EquipmentNode['equipmentType'],
  children: readonly (string | null)[] = [],
): EquipmentNode {
  return {
    id,
    kind: 'EQUIPMENT',
    name: id,
    deviceId: 'device-1',
    parentId: 'device-1',
    parentEquipmentId: null,
    equipmentType,
    childMode: 'POSITIONAL',
    children,
    accessPorts: [],
    lifecycle: 'ACTIVE',
    pinned: false,
    createdAt: stamp,
    updatedAt: stamp,
  };
}

describe('CAL-01 breaker UI contract', () => {
  it('keeps panel columns compact and exposes calibration only in breaker detail', () => {
    const breaker = node('Breaker A', 'CIRCUIT_BREAKER');
    const panel = node('Panel A', 'PANEL', [breaker.id]);
    const byId = new Map([panel, breaker].map((item) => [item.id, item]));
    const reading: CompositionBreakerTelemetry = {
      status: 'LIVE',
      voltageV: -53.76,
      currentA: 9.58,
      rawCurrentA: 9.01,
      currentCalibrationFactor: 1.0638,
      currentCalibrationVersion: 'CAL-001',
      powerW: 515.0208,
      energyKwh: 0.0063,
      receivedAt: stamp,
      sourceIdentity: 'AMC16-FDK',
      sourcePointId: '0_1_1',
    };
    const readings = { [breaker.id]: reading };

    const panelMarkup = renderWithIntl(
      <EquipmentContractViews root={panel} equipmentById={byId} readings={readings} />,
    );
    expect(panelMarkup).toContain('I · A');
    expect(panelMarkup).not.toContain('Adjustment +6.38%');
    expect(panelMarkup).not.toContain('Measurement detail');

    const breakerMarkup = renderWithIntl(
      <EquipmentContractViews root={breaker} equipmentById={byId} readings={readings} />,
    );
    expect(breakerMarkup).toContain('Adjustment +6.38%');
    expect(breakerMarkup).toContain('Measurement detail');
    expect(breakerMarkup).toContain('Original current: 9.01 A');
    expect(breakerMarkup).toContain('Equivalent factor: 1.0638');
    expect(breakerMarkup).toContain('Displayed current: 9.58 A');
  });

  it('shows the measurement context even when the active adjustment is implicitly zero', () => {
    const breaker = node('Breaker A', 'CIRCUIT_BREAKER');
    const byId = new Map([[breaker.id, breaker]]);
    const reading: CompositionBreakerTelemetry = {
      status: 'LIVE',
      voltageV: -53.79,
      currentA: 8.44,
      powerW: 453.9876,
      energyKwh: 0.0014,
      receivedAt: stamp,
      sourceIdentity: 'AMC16-FDK',
      sourcePointId: '0_1_2',
    };

    const markup = renderWithIntl(
      <EquipmentContractViews
        root={breaker}
        equipmentById={byId}
        readings={{ [breaker.id]: reading }}
      />,
    );

    expect(markup).toContain('Adjustment 0.00%');
    expect(markup).toContain('Measurement detail');
    expect(markup).toContain('Original current: 8.44 A');
    expect(markup).toContain('Applied adjustment: 0.00%');
    expect(markup).toContain('Equivalent factor: 1.0000');
    expect(markup).toContain('Displayed current: 8.44 A');
  });

});
