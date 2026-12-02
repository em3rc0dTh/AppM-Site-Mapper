import {
  bindingPointIdsForWirePoint,
  detectBfdbWireProfile,
  expandBfdbWirePoint,
  type BfdbWireProfile,
} from './bfdb-wire-layout';
import type { TelemetryBinding, TelemetrySample, NormalizedTelemetryMessage } from './entities';

const METRICS = {
  VOLTAGE: { key: 'voltageV', unit: 'V' },
  CURRENT: { key: 'currentA', unit: 'A' },
  POWER: { key: 'powerW', unit: 'W' },
  ENERGY: { key: 'energyKwh', unit: 'kWh' },
} as const;
type MetricName = keyof typeof METRICS;

function numeric(value: unknown): number | undefined {
  if (typeof value === 'number') return Number.isFinite(value) ? value : undefined;
  if (typeof value !== 'string' || !value.trim()) return undefined;
  const number = Number(value);
  return Number.isFinite(number) ? number : undefined;
}

/**
 * Project an accepted BFDB message to each exact breaker Equipment Latest State.
 *
 * The field Acrel payload may carry two breakers inside one raw MQTT object
 * (U1/I1/P1/EP1 and U2/I2/P2/EP2). Channel-qualified sourcePointIds keep
 * those two physical circuits independent without inventing measurements.
 */
export function buildBoundBfdbEquipmentPatches(
  message: NormalizedTelemetryMessage,
  bindings: readonly TelemetryBinding[],
  eligibleBreakerIds: ReadonlySet<string>,
  // Runtime supplies the canonical physical location; never trust a stale
  // sourcePointId as evidence that a breaker belongs to that meter.
  physicalLocations?: ReadonlyMap<
    string,
    { readonly panelLabel: string; readonly position: number }
  >,
  wireProfile?: BfdbWireProfile,
): readonly TelemetrySample[] {
  if (message.protocol !== 'BFDB') return [];

  const patches: TelemetrySample[] = [];
  const observedAt = message.sourceObservedAt ?? message.receivedAt;
  const profile = wireProfile ?? detectBfdbWireProfile(message.reported);

  for (const [rawPointId, raw] of Object.entries(message.reported)) {
    if (!raw || typeof raw !== 'object' || Array.isArray(raw)) continue;
    const rawFields = raw as Readonly<Record<string, unknown>>;

    for (const point of expandBfdbWirePoint(rawPointId, rawFields, profile)) {
      const acceptedPointIds = bindingPointIdsForWirePoint(point, profile);
      const links = bindings.filter(
        (binding) =>
          binding.lifecycle === 'ACTIVE' &&
          binding.protocol === 'MQTT' &&
          binding.sourceIdentity === message.sourceIdentity &&
          binding.targetType === 'EQUIPMENT' &&
          Boolean(binding.sourcePointId && acceptedPointIds.includes(binding.sourcePointId)) &&
          eligibleBreakerIds.has(binding.targetId) &&
          Object.hasOwn(METRICS, binding.metric.toUpperCase()),
      );
      if (!links.length) continue;

      if (physicalLocations && profile === 'FIELD_DUAL_12') {
        const assigned = physicalLocations.get(links[0]!.targetId);
        if (
          !assigned ||
          assigned.panelLabel !== point.panelLabel ||
          assigned.position !== point.panelPosition
        )
          continue;
      }

      // A channel-qualified point may not be attributed to two breakers or
      // duplicate semantic metrics.
      const sourcePointBindings = bindings.filter(
        (binding) =>
          binding.lifecycle === 'ACTIVE' &&
          binding.protocol === 'MQTT' &&
          binding.sourceIdentity === message.sourceIdentity &&
          Boolean(binding.sourcePointId && acceptedPointIds.includes(binding.sourcePointId)) &&
          binding.targetType === 'EQUIPMENT' &&
          Object.hasOwn(METRICS, binding.metric.toUpperCase()),
      );
      if (new Set(sourcePointBindings.map((binding) => binding.targetId)).size !== 1) continue;
      if (new Set(links.map((binding) => binding.metric.toUpperCase())).size !== links.length)
        continue;

      const wireByMetric = {
        VOLTAGE: point.fields.voltage,
        CURRENT: point.fields.current,
        POWER: point.fields.power,
        ENERGY: point.fields.energy,
      } as const;

      const reported: Record<string, unknown> = {};
      for (const link of links) {
        const metricName = link.metric.toUpperCase() as MetricName;
        // Device-reported P/EP are retained in the parent raw MQTT payload only.
        // Point LIVE state is built from authoritative voltage/current and the
        // application derivation layer supplies power/energy.
        if (metricName !== 'VOLTAGE' && metricName !== 'CURRENT') continue;
        const field = METRICS[metricName];
        const wireField = wireByMetric[metricName];
        const value = numeric(rawFields[wireField]);
        if (value !== undefined) {
          reported[field.key] = { value, unit: field.unit, observedAt, origin: 'SOURCE' };
        }
      }
      if (
        rawFields.state !== undefined &&
        (typeof rawFields.state === 'string' || typeof rawFields.state === 'number')
      ) {
        reported.state = String(rawFields.state);
      }
      if (!Object.keys(reported).length) continue;

      const breakerId = links[0]!.targetId;
      patches.push({
        bindingId: links[0]!.id,
        metricBindingIds: links.map((binding) => binding.id),
        sourcePointId: links[0]!.sourcePointId ?? point.bindingPointId,
        modbusPointId: point.modbusPointId,
        targetId: breakerId,
        targetType: 'EQUIPMENT',
        entityId: breakerId,
        entityKind: 'EQUIPMENT',
        sourceIdentity: message.sourceIdentity,
        receivedAt: message.receivedAt,
        protocol: 'BFDB',
        reported,
        ...(message.messageId ? { messageId: message.messageId } : {}),
        ...(message.sourceObservedAt ? { sourceObservedAt: message.sourceObservedAt } : {}),
        ...(message.sourceSentAt ? { sourceSentAt: message.sourceSentAt } : {}),
      });
    }
  }
  return patches;
}
