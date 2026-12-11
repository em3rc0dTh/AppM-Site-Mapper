import { randomUUID } from 'node:crypto';
import type { Db, Document, OptionalUnlessRequiredId } from 'mongodb';

import type { EquipmentNode, TopologyNode } from '@/modules/topology/domain/entities';
import type { AlarmPolicy } from '@/modules/alarm/domain/policy';
import {
  readBreakerProtection,
  readBreakerRatingProvenance,
  type BreakerProtectionInput,
  type BreakerProtection,
  type BreakerProtectionPatchInput,
  type BreakerProtectionPatchChanges,
  type BreakerPolicyRemovalInput,
  type BreakerRatingProvenance,
} from '@/modules/power/domain/breaker-protection';
import { withIntegrityTransaction } from '@/shared/infrastructure/mongodb/integrity-transaction';

const CONTEXT_PREFIX = 'breaker-limits:';

export interface BreakerLimitView {
  readonly breakerId: string;
  readonly breakerName: string;
  readonly panelId: string;
  readonly panelName: string;
  readonly deviceId: string;
  readonly revision: number;
  readonly protection: BreakerProtection | null;
  /** Documentary/field nominal capacity, readable before an alarm policy is commissioned. */
  readonly nominalRatingA: number | null;
  readonly nominalProvenance: BreakerRatingProvenance | null;
  readonly policy: AlarmPolicy['overcurrent'] | null;
  readonly policyEnabled: boolean | null;
}

type BreakerChangedField = keyof BreakerProtectionPatchChanges | 'overcurrentPolicy';

type BreakerLimitEvent = {
  readonly id: string;
  readonly breakerId: string;
  readonly deviceId: string;
  readonly panelId: string;
  readonly actorId: string;
  readonly occurredAt: string;
  readonly previousRevision: number;
  readonly revision: number;
  readonly changedFields: readonly BreakerChangedField[];
  readonly before: BreakerProtection | null;
  readonly after: BreakerProtection | null;
  readonly beforePolicy: AlarmPolicy['overcurrent'] | null;
  readonly afterPolicy: AlarmPolicy['overcurrent'] | null;
  readonly policyId: string;
};

function safeBreaker(node: TopologyNode | null): EquipmentNode {
  if (
    !node ||
    node.kind !== 'EQUIPMENT' ||
    node.equipmentType !== 'CIRCUIT_BREAKER' ||
    node.lifecycle !== 'ACTIVE' ||
    node.retirement
  )
    throw new Error('BREAKER_NOT_FOUND');
  return node;
}

function positive(value: unknown): value is number {
  return typeof value === 'number' && Number.isFinite(value) && value > 0 && value <= 100_000;
}

function sameProvenance(
  left: BreakerRatingProvenance | null,
  right: BreakerRatingProvenance | null,
): boolean {
  if (!left || !right) return left === right;
  return (
    left.source === right.source &&
    left.verified === right.verified &&
    (left.reference ?? '') === (right.reference ?? '')
  );
}

export class BreakerLimitService {
  constructor(private readonly db: Db) {}

  private async context(id: string, session?: import('mongodb').ClientSession) {
    const nodes = this.db.collection<TopologyNode & Document>('topology_nodes');
    const options = session ? { session } : {};
    const breaker = safeBreaker(await nodes.findOne({ id }, options));
    const panel = breaker.parentEquipmentId
      ? await nodes.findOne({ id: breaker.parentEquipmentId }, options)
      : null;
    const device = await nodes.findOne({ id: breaker.deviceId }, options);
    if (
      !panel ||
      panel.kind !== 'EQUIPMENT' ||
      panel.equipmentType !== 'PANEL' ||
      panel.lifecycle !== 'ACTIVE' ||
      panel.retirement ||
      panel.deviceId !== breaker.deviceId ||
      !device ||
      device.kind !== 'DEVICE' ||
      device.deviceType !== 'BDFB' ||
      device.lifecycle !== 'ACTIVE' ||
      device.retirement
    )
      throw new Error('BREAKER_TOPOLOGY_CONFLICT');
    if (!panel.children.includes(breaker.id)) throw new Error('BREAKER_TOPOLOGY_CONFLICT');
    return { breaker, panel, device };
  }

  async get(id: string): Promise<BreakerLimitView> {
    const { breaker, panel, device } = await this.context(id);
    const policies = await this.db
      .collection<AlarmPolicy & Document>('alarm_policies')
      .find({ targetType: 'EQUIPMENT', targetId: id, overcurrent: { $exists: true } })
      .toArray();
    if (policies.length > 1) throw new Error('BREAKER_POLICY_AMBIGUOUS');

    const legacyRating = breaker.attributes?.ratedCurrentA;
    const nominalRatingA = positive(legacyRating) ? legacyRating : null;
    return {
      breakerId: breaker.id,
      breakerName: breaker.name,
      panelId: panel.id,
      panelName: panel.name,
      deviceId: device.id,
      revision: breaker.revision ?? 0,
      protection: readBreakerProtection(breaker.attributes),
      nominalRatingA,
      nominalProvenance:
        nominalRatingA === null
          ? null
          : readBreakerRatingProvenance(breaker.attributes?.ratedCurrentProvenance),
      policy: policies[0]?.overcurrent ?? null,
      policyEnabled: policies[0]?.enabled ?? null,
    };
  }

  async patch(
    id: string,
    input: BreakerProtectionPatchInput,
    actorId: string,
  ): Promise<BreakerLimitView> {
    await withIntegrityTransaction(this.db, async (session) => {
      const { breaker, panel, device } = await this.context(id, session);
      const previousRevision = breaker.revision ?? 0;
      if (previousRevision !== input.expectedRevision) throw new Error('BREAKER_STALE_WRITE');

      const before = readBreakerProtection(breaker.attributes);
      if (breaker.attributes?.breakerProtection !== undefined && !before) {
        throw new Error('BREAKER_EXISTING_RATING_INVALID');
      }

      const rawLegacyRating = breaker.attributes?.ratedCurrentA;
      if (rawLegacyRating !== undefined && !positive(rawLegacyRating)) {
        throw new Error('BREAKER_EXISTING_RATING_INVALID');
      }
      const legacyRating = positive(rawLegacyRating) ? rawLegacyRating : null;
      const legacyProvenance = readBreakerRatingProvenance(
        breaker.attributes?.ratedCurrentProvenance,
      );

      const policies = this.db.collection<AlarmPolicy & Document>('alarm_policies');
      const existing = await policies
        .find(
          {
            targetType: 'EQUIPMENT',
            targetId: id,
            overcurrent: { $exists: true },
          },
          { session },
        )
        .toArray();
      if (existing.length > 1) throw new Error('BREAKER_POLICY_AMBIGUOUS');
      const policy = existing[0];

      const previousRating = before?.ratedCurrentA ?? legacyRating;
      const previousProvenance =
        before?.provenance ??
        legacyProvenance ??
        (previousRating !== null
          ? ({ source: 'PROVISIONAL_STANDARD', verified: false } as const)
          : null);
      const previousAssert = before?.assertAboveA ?? policy?.overcurrent?.assertAboveA ?? null;
      const previousClear = before?.clearBelowA ?? policy?.overcurrent?.clearBelowA ?? null;

      const nextRating = input.changes.ratedCurrentA ?? previousRating;
      const nextAssert = input.changes.assertAboveA ?? previousAssert;
      const nextClear = input.changes.clearBelowA ?? previousClear;
      const nextProvenance = input.changes.provenance ?? previousProvenance;

      if (!positive(nextRating) || !positive(nextAssert) || !positive(nextClear)) {
        throw new Error('INVALID_BREAKER_LIMITS');
      }
      if (nextClear >= nextAssert) throw new Error('INVALID_BREAKER_HYSTERESIS');
      if (!nextProvenance) throw new Error('INVALID_BREAKER_PROVENANCE');

      const changedFields: BreakerChangedField[] = [];
      if (
        input.changes.ratedCurrentA !== undefined &&
        input.changes.ratedCurrentA !== previousRating
      ) {
        changedFields.push('ratedCurrentA');
      }
      if (
        input.changes.assertAboveA !== undefined &&
        input.changes.assertAboveA !== previousAssert
      ) {
        changedFields.push('assertAboveA');
      }
      if (input.changes.clearBelowA !== undefined && input.changes.clearBelowA !== previousClear) {
        changedFields.push('clearBelowA');
      }
      if (
        input.changes.provenance !== undefined &&
        !sameProvenance(input.changes.provenance, previousProvenance)
      ) {
        changedFields.push('provenance');
      }

      // A PATCH that resolves to the current snapshot is idempotent: no new revision or audit event.
      if (changedFields.length === 0) return;

      const ratingChanged = changedFields.includes('ratedCurrentA');
      const provenanceChanged = changedFields.includes('provenance');

      // Existing documentary/field ratings remain authoritative unless the operator enters
      // the explicit rating-reconciliation workflow. Threshold-only changes never hit this guard.
      if (
        legacyRating !== null &&
        (ratingChanged || provenanceChanged) &&
        (nextProvenance.source === 'PROVISIONAL_STANDARD' || nextRating !== legacyRating)
      ) {
        throw new Error('EXISTING_RATING_REQUIRES_RECONCILIATION');
      }
      if (legacyProvenance?.verified && provenanceChanged && !nextProvenance.verified) {
        throw new Error('VERIFIED_RATING_DOWNGRADE_FORBIDDEN');
      }
      if (before?.provenance.verified && provenanceChanged && !nextProvenance.verified) {
        throw new Error('VERIFIED_RATING_DOWNGRADE_FORBIDDEN');
      }

      const bindings = await this.db
        .collection('telemetry_bindings')
        .find(
          {
            targetType: 'EQUIPMENT',
            targetId: id,
            protocol: 'MQTT',
            metric: 'CURRENT',
            lifecycle: 'ACTIVE',
          },
          { session },
        )
        .toArray();
      if (
        bindings.length !== 1 ||
        typeof bindings[0]?.sourceIdentity !== 'string' ||
        !bindings[0].sourceIdentity.trim() ||
        typeof bindings[0]?.sourcePointId !== 'string' ||
        !bindings[0].sourcePointId.trim()
      ) {
        throw new Error('BREAKER_CURRENT_BINDING_REQUIRED');
      }

      const now = new Date().toISOString();
      const revision = previousRevision + 1;
      const after: BreakerProtection = {
        ratedCurrentA: nextRating,
        assertAboveA: nextAssert,
        clearBelowA: nextClear,
        provenance: nextProvenance,
        updatedAt: now,
        updatedBy: actorId,
      };

      if (policy?.sourceIdentity && policy.sourceIdentity !== bindings[0]!.sourceIdentity) {
        throw new Error('BREAKER_POLICY_SOURCE_MISMATCH');
      }

      const overcurrent = {
        ...(policy?.overcurrent ?? {}),
        assertAboveA: nextAssert,
        clearBelowA: nextClear,
        debounceSamples: policy?.overcurrent?.debounceSamples ?? 2,
        recoverySamples: policy?.overcurrent?.recoverySamples ?? 2,
        severity: policy?.overcurrent?.severity ?? ('CRITICAL' as const),
      };
      const policyId = policy?.id ?? `${CONTEXT_PREFIX}${id}`;
      const nodes = this.db.collection('topology_nodes');
      const revisionFilter =
        breaker.revision === undefined
          ? { revision: { $exists: false }, updatedAt: breaker.updatedAt }
          : { revision: breaker.revision };
      const result = await nodes.updateOne(
        {
          id,
          kind: 'EQUIPMENT',
          equipmentType: 'CIRCUIT_BREAKER',
          lifecycle: 'ACTIVE',
          ...revisionFilter,
        },
        {
          $set: {
            'attributes.breakerProtection': after,
            revision,
            updatedAt: now,
          },
        },
        { session },
      );
      if (result.matchedCount !== 1) throw new Error('BREAKER_STALE_WRITE');

      const thresholdsChanged =
        changedFields.includes('assertAboveA') || changedFields.includes('clearBelowA');
      if (policy && thresholdsChanged) {
        const updated = await policies.updateOne(
          { id: policy.id, updatedAt: policy.updatedAt },
          { $set: { overcurrent, updatedAt: now } },
          { session },
        );
        if (updated.matchedCount !== 1) throw new Error('BREAKER_POLICY_STALE_WRITE');
      } else if (!policy) {
        const created: AlarmPolicy = {
          id: policyId,
          targetType: 'EQUIPMENT',
          targetId: id,
          sourceContext: `${CONTEXT_PREFIX}${id}`,
          sourceIdentity: bindings[0]!.sourceIdentity as string,
          enabled: true,
          overcurrent,
          createdAt: now,
          updatedAt: now,
        };
        await policies.insertOne(created as OptionalUnlessRequiredId<AlarmPolicy & Document>, {
          session,
        });
      }

      const event: BreakerLimitEvent = {
        id: randomUUID(),
        breakerId: id,
        deviceId: device.id,
        panelId: panel.id,
        actorId,
        occurredAt: now,
        previousRevision,
        revision,
        changedFields,
        before,
        after,
        beforePolicy: policy?.overcurrent ?? null,
        afterPolicy: overcurrent,
        policyId,
      };
      await this.db
        .collection<BreakerLimitEvent & Document>('breaker_limit_events')
        .insertOne(event as OptionalUnlessRequiredId<BreakerLimitEvent & Document>, { session });
    });
    return this.get(id);
  }

  async removeOvercurrentPolicy(
    id: string,
    input: BreakerPolicyRemovalInput,
    actorId: string,
  ): Promise<BreakerLimitView> {
    await withIntegrityTransaction(this.db, async (session) => {
      const { breaker, panel, device } = await this.context(id, session);
      const previousRevision = breaker.revision ?? 0;
      if (previousRevision !== input.expectedRevision) throw new Error('BREAKER_STALE_WRITE');

      const before = readBreakerProtection(breaker.attributes);
      const rawLegacyRating = breaker.attributes?.ratedCurrentA;
      if (rawLegacyRating !== undefined && !positive(rawLegacyRating)) {
        throw new Error('BREAKER_EXISTING_RATING_INVALID');
      }
      const legacyRating = positive(rawLegacyRating) ? rawLegacyRating : null;
      const legacyProvenance = readBreakerRatingProvenance(
        breaker.attributes?.ratedCurrentProvenance,
      );

      const policies = this.db.collection<AlarmPolicy & Document>('alarm_policies');
      const existing = await policies
        .find(
          {
            targetType: 'EQUIPMENT',
            targetId: id,
            overcurrent: { $exists: true },
          },
          { session },
        )
        .toArray();
      if (existing.length > 1) throw new Error('BREAKER_POLICY_AMBIGUOUS');
      const policy = existing[0];

      if (!policy && !before) return;

      const now = new Date().toISOString();
      const revision = previousRevision + 1;
      const nodes = this.db.collection<TopologyNode & Document>('topology_nodes');
      const revisionFilter =
        breaker.revision === undefined
          ? { revision: { $exists: false }, updatedAt: breaker.updatedAt }
          : { revision: breaker.revision };

      const ratingToPreserve = before?.ratedCurrentA ?? legacyRating;
      const provenanceToPreserve = before?.provenance ?? legacyProvenance;
      const setFields: Record<string, unknown> = {
        revision,
        updatedAt: now,
        ...(ratingToPreserve !== null ? { 'attributes.ratedCurrentA': ratingToPreserve } : {}),
        ...(provenanceToPreserve
          ? { 'attributes.ratedCurrentProvenance': provenanceToPreserve }
          : {}),
      };

      const result = await nodes.updateOne(
        {
          id,
          kind: 'EQUIPMENT',
          equipmentType: 'CIRCUIT_BREAKER',
          lifecycle: 'ACTIVE',
          ...revisionFilter,
        },
        {
          $set: setFields,
          $unset: { 'attributes.breakerProtection': '' },
        },
        { session },
      );
      if (result.matchedCount !== 1) throw new Error('BREAKER_STALE_WRITE');

      if (policy) {
        const metadataKeys = new Set([
          '_id',
          'id',
          'targetType',
          'targetId',
          'sourceContext',
          'sourceIdentity',
          'enabled',
          'createdAt',
          'updatedAt',
          'overcurrent',
        ]);
        const hasOtherRules = Object.keys(policy).some((key) => !metadataKeys.has(key));
        if (hasOtherRules) {
          const updated = await policies.updateOne(
            { id: policy.id, updatedAt: policy.updatedAt },
            { $unset: { overcurrent: '' }, $set: { updatedAt: now } },
            { session },
          );
          if (updated.matchedCount !== 1) throw new Error('BREAKER_POLICY_STALE_WRITE');
        } else {
          const deleted = await policies.deleteOne(
            { id: policy.id, updatedAt: policy.updatedAt },
            { session },
          );
          if (deleted.deletedCount !== 1) throw new Error('BREAKER_POLICY_STALE_WRITE');
        }
      }

      const sourceContext = policy?.sourceContext ?? CONTEXT_PREFIX + id;
      const correlationKey = [id, 'OVERCURRENT', sourceContext].join('|');
      const occurrences = this.db.collection('alarm_occurrences');
      const active = await occurrences.findOne(
        { correlationKey, lifecycle: 'ACTIVE' },
        { session },
      );
      if (active && typeof active.id === 'string') {
        const resolved = await occurrences.updateOne(
          { id: active.id, lifecycle: 'ACTIVE' },
          {
            $set: {
              lifecycle: 'RESOLVED',
              resolvedAt: now,
              lastObservedAt: now,
              updatedAt: now,
            },
          },
          { session },
        );
        if (resolved.matchedCount === 1) {
          await this.db.collection('alarm_transitions').insertOne(
            {
              id: randomUUID(),
              alarmOccurrenceId: active.id,
              fromState: 'ACTIVE',
              toState: 'RESOLVED',
              occurredAt: now,
              reason: 'POLICY_REMOVED',
              evidenceRefs: [],
            },
            { session },
          );
        }
      }

      const event: BreakerLimitEvent = {
        id: randomUUID(),
        breakerId: id,
        deviceId: device.id,
        panelId: panel.id,
        actorId,
        occurredAt: now,
        previousRevision,
        revision,
        changedFields: ['overcurrentPolicy'],
        before,
        after: null,
        beforePolicy: policy?.overcurrent ?? null,
        afterPolicy: null,
        policyId: policy?.id ?? CONTEXT_PREFIX + id,
      };
      await this.db
        .collection<BreakerLimitEvent & Document>('breaker_limit_events')
        .insertOne(event as OptionalUnlessRequiredId<BreakerLimitEvent & Document>, { session });
    });
    return this.get(id);
  }

  async update(
    id: string,
    input: BreakerProtectionInput,
    actorId: string,
  ): Promise<BreakerLimitView> {
    return this.patch(
      id,
      {
        expectedRevision: input.expectedRevision,
        changes: {
          ratedCurrentA: input.ratedCurrentA,
          assertAboveA: input.assertAboveA,
          clearBelowA: input.clearBelowA,
          provenance: input.provenance,
        },
        ...(input.verificationConfirmed === true ? { verificationConfirmed: true } : {}),
      },
      actorId,
    );
  }

  async history(id: string): Promise<readonly BreakerLimitEvent[]> {
    await this.context(id);
    return this.db
      .collection<BreakerLimitEvent & Document>('breaker_limit_events')
      .find({ breakerId: id }, { projection: { _id: 0 } })
      .sort({ occurredAt: -1 })
      .limit(100)
      .toArray();
  }
}

