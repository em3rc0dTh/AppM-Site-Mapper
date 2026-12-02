import { createHash } from 'node:crypto';
import { AutomaticBfdbBindingReconciler } from './automatic-bfdb-binding-reconciler';
import { BfdbDerivedElectricalEngine } from './bfdb-derived-electrical';
import { TelemetryIdentityResolver } from './telemetry-identity-resolver';
import type { TelemetryBindingRepository } from '@/modules/telemetry/application/telemetry-binding-repository';
import { TelemetryHub } from '@/modules/telemetry/application/telemetry-hub';
import type { TelemetryHistoryWriter } from '@/modules/telemetry/application/telemetry-history-writer';
import { BdfbProjectionService } from '@/modules/power/application/bdfb-projection-service';
import { buildBfdbBreakerReadings } from '@/modules/telemetry/domain/bfdb';
import { buildBoundBfdbEquipmentPatches } from '@/modules/telemetry/domain/bfdb-bound-point';
import { resolveBfdbWireProfile } from '@/modules/telemetry/domain/bfdb-wire-layout';
import {
  applyCurrentCalibrationToBreakerReadings,
  applyCurrentCalibrationToEquipmentSample,
} from '@/modules/telemetry/domain/measurement-calibration';
import type {
  TelemetryBinding,
  TelemetrySample,
  TelemetryTargetType,
} from '@/modules/telemetry/domain/entities';
import {
  normalizeTelemetry,
  type TelemetryNormalizationError,
  type TelemetryNormalizerOptions,
} from '@/modules/telemetry/domain/normalizer';
import type { TopologyRepository } from '@/modules/topology/application/topology-repository';
import { failure, success, type Result } from '@/shared/domain/result';

export type TelemetryIngestError =
  | TelemetryNormalizationError
  | 'UNKNOWN_SOURCE'
  | 'AMBIGUOUS_SOURCE_BINDING'
  | 'INVALID_BINDING_TARGET';

export interface TelemetryIntegrationOptions {
  readonly configuredBindings?: readonly TelemetryBinding[];
  /** Maximum real receive gap eligible for BFDB derived-energy integration. */
  readonly derivedEnergyMaxGapMs?: number;
}

interface ResolvedTarget {
  readonly id: string;
  readonly type: TelemetryTargetType;
}

export class TelemetryService {
  private readonly electricalDerivation: BfdbDerivedElectricalEngine;

  constructor(
    private readonly topologyRepository: TopologyRepository,
    private readonly hub: TelemetryHub,
    private readonly normalizerOptions: TelemetryNormalizerOptions,
    private readonly integrationOptions: TelemetryIntegrationOptions = {},
    private readonly bindingRepository?: TelemetryBindingRepository,
    private readonly historyWriter?: TelemetryHistoryWriter,
  ) {
    this.electricalDerivation = new BfdbDerivedElectricalEngine(
      historyWriter,
      integrationOptions.derivedEnergyMaxGapMs,
    );
  }

  async ingest(
    topic: string,
    payload: Uint8Array,
    receivedAt?: string,
  ): Promise<Result<TelemetrySample, TelemetryIngestError>> {
    const normalized = normalizeTelemetry(topic, payload, this.normalizerOptions, receivedAt);
    if (!normalized.ok) return normalized;

    let bindings = await this.bindingsFor(normalized.value.sourceIdentity);
    const sourceBindings = bindings.filter(
      (binding) => !binding.sourcePointId && binding.metric.toUpperCase() === 'SOURCE',
    );

    // Persisted SOURCE mappings take priority over deprecated environment aliases.
    // An invalid persisted mapping fails closed; it is never silently reassigned.
    const persistedSourceBindings = sourceBindings.filter(
      (binding) => !binding.id.startsWith('env:mqtt:'),
    );
    if (persistedSourceBindings.length > 1) return failure('AMBIGUOUS_SOURCE_BINDING');
    const configuredSourceBindings = sourceBindings.filter((binding) =>
      binding.id.startsWith('env:mqtt:'),
    );
    if (configuredSourceBindings.length > 1) return failure('AMBIGUOUS_SOURCE_BINDING');

    let sourceBinding = persistedSourceBindings[0] ?? configuredSourceBindings[0];
    let target = sourceBinding ? await this.resolveTarget(sourceBinding) : null;
    if (sourceBinding && !target && !sourceBinding.id.startsWith('env:mqtt:')) {
      return failure('INVALID_BINDING_TARGET');
    }

    if (!target) {
      const discovered = await this.discoverSourceBinding(normalized.value.sourceIdentity);
      const resolved =
        discovered.ok || discovered.error !== 'UNKNOWN_SOURCE'
          ? discovered
          : await this.inferSourceBinding(normalized.value.sourceIdentity, bindings);
      if (!resolved.ok)
        return failure(
          sourceBinding && resolved.error === 'UNKNOWN_SOURCE'
            ? 'INVALID_BINDING_TARGET'
            : resolved.error,
        );
      sourceBinding = resolved.value;
      target = await this.resolveTarget(sourceBinding);
    }
    if (!target || !sourceBinding) return failure('INVALID_BINDING_TARGET');

    if (sourceBinding.attributes?.discovery === 'UNIQUE_INVENTORY_SN' && target.type === 'DEVICE') {
      const matches = await this.topologyRepository.findActiveBySerialNumber(
        normalized.value.sourceIdentity,
      );
      const match = matches.length === 1 ? matches[0] : undefined;
      if (
        match?.kind === 'EQUIPMENT' &&
        match.id === sourceBinding.attributes.matchedNodeId &&
        match.equipmentType === 'CHASSIS' &&
        match.parentEquipmentId === null &&
        match.deviceId === target.id &&
        (await new TelemetryIdentityResolver(this.topologyRepository).valid(match))
      ) {
        sourceBinding = {
          ...sourceBinding,
          targetId: match.id,
          targetType: 'EQUIPMENT',
          attributes: {
            ...sourceBinding.attributes,
            previousTargetId: target.id,
            identityVersion: 2,
          },
          updatedAt: new Date().toISOString(),
        };
        await this.bindingRepository?.replace(sourceBinding);
        target = { id: match.id, type: 'EQUIPMENT' };
      }
    }

    // Revalidate every unique-SN association. Never silently migrate old parent bindings.
    if (
      sourceBinding.id.startsWith('env:mqtt:') ||
      sourceBinding.attributes?.discovery === 'UNIQUE_INVENTORY_SN'
    ) {
      const matches = await this.topologyRepository.findActiveBySerialNumber(
        normalized.value.sourceIdentity,
      );
      if (matches.length > 1) return failure('AMBIGUOUS_SOURCE_BINDING');
      const match = matches[0];
      if (
        sourceBinding.attributes?.discovery === 'UNIQUE_INVENTORY_SN' &&
        (!match || match.id !== sourceBinding.attributes.matchedNodeId)
      )
        return failure('INVALID_BINDING_TARGET');
      if (
        match &&
        (match.id !== target.id ||
          !(await new TelemetryIdentityResolver(this.topologyRepository).valid(match)))
      )
        return failure('AMBIGUOUS_SOURCE_BINDING');
    }

    let breakerReadings: ReturnType<typeof buildBfdbBreakerReadings> = {
      readings: [],
      unmappedPointIds: [],
    };

    const sourceNode = await this.topologyRepository.getById(target.id);
    const ownerId = sourceNode?.kind === 'EQUIPMENT' ? sourceNode.deviceId : target.id;
    const equipmentForOwner =
      normalized.value.protocol === 'BFDB' &&
      (target.type === 'DEVICE' || target.type === 'EQUIPMENT')
        ? await this.topologyRepository.listEquipmentForDevice(ownerId)
        : [];
    const equipmentById = new Map(equipmentForOwner.map((item) => [item.id, item]));

    // Site Mapper topology is the physical authority. MQTT never creates a breaker.
    // When a BFDB point matches an already-existing panel/position uniquely, persist
    // only the metrics actually present in the packet and immediately reuse them.
    if (normalized.value.protocol === 'BFDB' && this.bindingRepository) {
      const created = await new AutomaticBfdbBindingReconciler(
        this.topologyRepository,
        this.bindingRepository,
      ).reconcile(normalized.value, ownerId, bindings);
      if (created.length) bindings = await this.bindingsFor(normalized.value.sourceIdentity);
    }

    const wireProfileResolution =
      normalized.value.protocol === 'BFDB'
        ? resolveBfdbWireProfile(normalized.value.reported, bindings)
        : null;

    if (target.type === 'DEVICE' || target.type === 'EQUIPMENT') {
      const projection = await new BdfbProjectionService(this.topologyRepository).get(ownerId);
      if (projection) {
        breakerReadings = buildBfdbBreakerReadings(
          projection,
          normalized.value,
          bindings,
          wireProfileResolution?.effective,
        );
      }
    }

    if (normalized.value.protocol === 'BFDB' && breakerReadings.readings.length) {
      const calibratedReadings = applyCurrentCalibrationToBreakerReadings(
        breakerReadings.readings,
        equipmentById,
      );
      breakerReadings = {
        ...breakerReadings,
        readings: this.historyWriter?.projectCanonicalSample
          ? calibratedReadings
          : await this.electricalDerivation.applyBreakerReadings(
              calibratedReadings,
              normalized.value.messageId,
            ),
      };
    }

    const sample: TelemetrySample = {
      bindingId: sourceBinding.id,
      targetId: target.id,
      targetType: target.type,
      entityId: target.id,
      entityKind: target.type,
      sourceIdentity: normalized.value.sourceIdentity,
      topic: normalized.value.topic,
      ...(sourceNode?.name ? { targetName: sourceNode.name } : {}),
      reported: normalized.value.reported,
      receivedAt: normalized.value.receivedAt,
      protocol: normalized.value.protocol,
      ...(wireProfileResolution
        ? {
            wireProfile: wireProfileResolution.effective,
            wireProfileSource: wireProfileResolution.source,
            ...(wireProfileResolution.mismatch ? { wireProfileMismatch: true } : {}),
            ...(wireProfileResolution.declarationConflict
              ? { wireProfileDeclarationConflict: true }
              : {}),
          }
        : {}),
      ...(normalized.value.messageId ? { messageId: normalized.value.messageId } : {}),
      ...(normalized.value.sourceObservedAt
        ? { sourceObservedAt: normalized.value.sourceObservedAt }
        : {}),
      ...(normalized.value.sourceSentAt ? { sourceSentAt: normalized.value.sourceSentAt } : {}),
      ...(breakerReadings.readings.length ? { breakerReadings: breakerReadings.readings } : {}),
      ...(breakerReadings.unmappedPointIds.length
        ? { unmappedPointIds: breakerReadings.unmappedPointIds }
        : {}),
    };

    const primarySample =
      normalized.value.protocol === 'BFDB' && this.historyWriter?.projectCanonicalSample
        ? await this.projectCanonical(sample)
        : sample;

    // For BFDB, P1/P2 are the operational authority: publish only the canonical
    // transaction result. Other protocols retain the existing non-blocking
    // historian behavior.
    this.hub.publish(primarySample);
    if (primarySample === sample) void this.captureHistory(sample);
    // Point-level telemetry belongs to its canonical Equipment even when the
    // BDFB electrical path is not yet commissioned (no POWER OUTPUT AccessPort).
    // Source identity and raw point mapping must both be explicit and active.
    if (normalized.value.protocol === 'BFDB' && target.type !== 'ACCESS_PORT') {
      const breakerTargets = new Set(
        bindings
          .filter(
            (b) =>
              b.lifecycle === 'ACTIVE' &&
              b.protocol === 'MQTT' &&
              b.targetType === 'EQUIPMENT' &&
              b.sourcePointId &&
              ['VOLTAGE', 'CURRENT', 'POWER', 'ENERGY'].includes(b.metric.toUpperCase()),
          )
          .map((b) => b.targetId),
      );
      if (breakerTargets.size) {
        // Resolve inventory once per source packet, not once for every circuit.
        const equipment = equipmentForOwner;
        const byId = equipmentById;
        const verified = new Set<string>();
        const physicalLocations = new Map<string, { panelLabel: string; position: number }>();
        const identityResolver = new TelemetryIdentityResolver(this.topologyRepository);
        const ownSourceBindings = this.bindingRepository
          ? await this.bindingRepository.listForTargets('EQUIPMENT', [...breakerTargets])
          : bindings;
        for (const id of breakerTargets) {
          if (id === target.id) continue;
          const breaker = byId.get(id);
          if (
            !breaker ||
            breaker.lifecycle !== 'ACTIVE' ||
            breaker.equipmentType !== 'CIRCUIT_BREAKER' ||
            !(await identityResolver.valid(breaker))
          )
            continue;
          // A breaker with an independent publisher owns its telemetry.
          if (
            ownSourceBindings.some(
              (b) =>
                b.targetType === 'EQUIPMENT' &&
                b.targetId === id &&
                b.lifecycle === 'ACTIVE' &&
                b.protocol === 'MQTT' &&
                !b.sourcePointId &&
                b.metric.toUpperCase() === 'SOURCE',
            )
          )
            continue;
          // Legacy packets remain eligible without a positional panel.
          // FIELD_DUAL_12 is guarded separately using physicalLocations.
          verified.add(id);
          const panel = breaker.parentEquipmentId ? byId.get(breaker.parentEquipmentId) : undefined;
          if (!panel || panel.equipmentType !== 'PANEL' || panel.childMode !== 'POSITIONAL')
            continue;
          const position = panel.children.indexOf(breaker.id) + 1;
          if (position <= 0) continue;
          physicalLocations.set(id, { panelLabel: panel.name, position });
        }
        const calibratedPatches = buildBoundBfdbEquipmentPatches(
          normalized.value,
          bindings,
          verified,
          physicalLocations,
          wireProfileResolution?.effective,
        ).map((patch) => applyCurrentCalibrationToEquipmentSample(patch, byId.get(patch.targetId)));

        if (this.historyWriter?.projectCanonicalSample) {
          for (const patch of calibratedPatches) {
            const own = await this.projectCanonical(patch);
            this.hub.publish(own);
          }
        } else {
          const ownPatches =
            await this.electricalDerivation.applyEquipmentSamples(calibratedPatches);
          for (const own of ownPatches) {
            this.hub.publish(own);
            void this.captureHistory(own);
          }
        }
      }
    }
    return success(this.hub.latest(target.id) ?? primarySample);
  }

  private async projectCanonical(sample: TelemetrySample): Promise<TelemetrySample> {
    const projector = this.historyWriter?.projectCanonicalSample;
    if (!projector) return sample;
    const maxGapMs = this.integrationOptions.derivedEnergyMaxGapMs ?? 120_000;
    return projector.call(this.historyWriter, sample, maxGapMs / 1000);
  }

  private async captureHistory(sample: TelemetrySample): Promise<void> {
    if (!this.historyWriter) return;
    try {
      if (this.historyWriter.writeDurable) {
        await this.historyWriter.writeDurable(sample);
      } else {
        await this.historyWriter.write(sample);
      }
    } catch {
      // Historian availability is intentionally isolated from LIVE delivery.
      // Diagnostics on the writer surface persistence failures independently.
    }
  }

  latest(targetId: string): TelemetrySample | null {
    return this.hub.latest(targetId);
  }

  snapshot(): readonly TelemetrySample[] {
    return this.hub.snapshot();
  }

  private async bindingsFor(sourceIdentity: string): Promise<readonly TelemetryBinding[]> {
    const configured = (this.integrationOptions.configuredBindings ?? []).filter(
      (binding) =>
        binding.lifecycle === 'ACTIVE' &&
        binding.protocol === 'MQTT' &&
        binding.sourceIdentity === sourceIdentity,
    );
    const persisted = this.bindingRepository
      ? await this.bindingRepository.listForSource('MQTT', sourceIdentity)
      : [];

    const merged = new Map<string, TelemetryBinding>();
    for (const binding of [...persisted, ...configured]) merged.set(binding.id, binding);
    return [...merged.values()];
  }

  private async inferSourceBinding(
    sourceIdentity: string,
    bindings: readonly TelemetryBinding[],
  ): Promise<Result<TelemetryBinding, TelemetryIngestError>> {
    const deviceIds = new Set<string>();

    for (const binding of bindings) {
      if (
        binding.lifecycle !== 'ACTIVE' ||
        binding.protocol !== 'MQTT' ||
        binding.sourceIdentity !== sourceIdentity ||
        !binding.sourcePointId
      ) {
        continue;
      }

      if (binding.targetType === 'DEVICE') {
        deviceIds.add(binding.targetId);
        continue;
      }

      if (binding.targetType === 'EQUIPMENT') {
        const equipment = await this.topologyRepository.getById(binding.targetId);
        if (equipment?.kind === 'EQUIPMENT' && equipment.lifecycle === 'ACTIVE') {
          deviceIds.add(equipment.deviceId);
        }
        continue;
      }

      if (binding.targetType === 'ACCESS_PORT') {
        const equipment = await this.topologyRepository.getEquipmentByAccessPortId(
          binding.targetId,
        );
        if (equipment?.lifecycle === 'ACTIVE') deviceIds.add(equipment.deviceId);
      }
    }

    if (deviceIds.size === 0) return failure('UNKNOWN_SOURCE');
    if (deviceIds.size !== 1) return failure('AMBIGUOUS_SOURCE_BINDING');

    const targetId = [...deviceIds][0]!;
    const target = await this.topologyRepository.getById(targetId);
    if (!target || target.kind !== 'DEVICE' || target.lifecycle !== 'ACTIVE') {
      return failure('INVALID_BINDING_TARGET');
    }

    const timestamp = new Date().toISOString();
    return success({
      id: `inferred:mqtt:${sourceIdentity}`,
      protocol: 'MQTT',
      sourceIdentity,
      metric: 'SOURCE',
      targetType: 'DEVICE',
      targetId,
      lifecycle: 'ACTIVE',
      createdAt: timestamp,
      updatedAt: timestamp,
    });
  }

  /** Resolve any uniquely identified active Equipment or Device; never guess circuit points. */
  private async discoverSourceBinding(
    sourceIdentity: string,
  ): Promise<Result<TelemetryBinding, TelemetryIngestError>> {
    if (!sourceIdentity || sourceIdentity.length > 120) return failure('UNKNOWN_SOURCE');
    const matches = await this.topologyRepository.findActiveBySerialNumber(sourceIdentity);
    if (matches.length === 0) return failure('UNKNOWN_SOURCE');
    if (matches.length > 1) return failure('AMBIGUOUS_SOURCE_BINDING');
    const match = matches[0]!;
    if (
      (match.kind !== 'DEVICE' && match.kind !== 'EQUIPMENT') ||
      !(await new TelemetryIdentityResolver(this.topologyRepository).valid(match))
    )
      return failure('INVALID_BINDING_TARGET');

    const timestamp = new Date().toISOString();
    const binding: TelemetryBinding = {
      id: `auto:mqtt:${createHash('sha256').update(sourceIdentity).digest('hex')}`,
      protocol: 'MQTT',
      sourceIdentity,
      metric: 'SOURCE',
      targetType: match.kind,
      targetId: match.id,
      lifecycle: 'ACTIVE',
      attributes: { discovery: 'UNIQUE_INVENTORY_SN', matchedNodeId: match.id },
      createdAt: timestamp,
      updatedAt: timestamp,
    };

    // Durable when a repository is provided (always true in the real runtime).
    // Unique Mongo index makes concurrent publications idempotent and prevents
    // two active SOURCE bindings for the same publisher identity.
    if (this.bindingRepository) {
      try {
        await this.bindingRepository.insert(binding);
      } catch (error) {
        // A competing process may have inserted the same source atomically.
        // Never swallow database outages or other persistence errors.
        if (!error || typeof error !== 'object' || !('code' in error) || error.code !== 11000)
          throw error;
        const persisted = (
          await this.bindingRepository.listForSource('MQTT', sourceIdentity)
        ).filter(
          (candidate) => !candidate.sourcePointId && candidate.metric.toUpperCase() === 'SOURCE',
        );
        if (
          persisted.length !== 1 ||
          persisted[0]?.targetType !== match.kind ||
          persisted[0]?.targetId !== match.id
        )
          return failure('AMBIGUOUS_SOURCE_BINDING');
        return success(persisted[0]);
      }
    }
    return success(binding);
  }

  private async resolveTarget(binding: TelemetryBinding): Promise<ResolvedTarget | null> {
    if (binding.targetType === 'ACCESS_PORT') {
      const equipment = await this.topologyRepository.getEquipmentByAccessPortId(binding.targetId);
      const port = equipment?.accessPorts.find(
        (candidate) => candidate.id === binding.targetId && candidate.lifecycle === 'ACTIVE',
      );
      return equipment && port ? { id: binding.targetId, type: 'ACCESS_PORT' } : null;
    }

    const node = await this.topologyRepository.getById(binding.targetId);
    if (!node || node.lifecycle !== 'ACTIVE' || node.kind !== binding.targetType) {
      return null;
    }

    return { id: node.id, type: binding.targetType };
  }
}
