/** S01 — canonical breaker protection settings, not SNMP shunt capacity. */
export type BreakerRatingSource =
  'PROVISIONAL_STANDARD' | 'FIELD_SURVEY' | 'MANUFACTURER' | 'CUSTOMER_DOCUMENT';

export interface BreakerRatingProvenance {
  readonly source: BreakerRatingSource;
  readonly verified: boolean;
  readonly reference?: string;
}

export interface BreakerProtection {
  readonly ratedCurrentA: number;
  readonly assertAboveA: number;
  readonly clearBelowA: number;
  readonly provenance: BreakerRatingProvenance;
  readonly updatedAt: string;
  readonly updatedBy: string;
}

export interface BreakerProtectionInput {
  readonly ratedCurrentA: number;
  readonly assertAboveA: number;
  readonly clearBelowA: number;
  readonly provenance: BreakerRatingProvenance;
  readonly expectedRevision: number;
  readonly verificationConfirmed?: boolean;
}

export interface BreakerProtectionPatchChanges {
  readonly ratedCurrentA?: number;
  readonly assertAboveA?: number;
  readonly clearBelowA?: number;
  readonly provenance?: BreakerRatingProvenance;
}

export interface BreakerProtectionPatchInput {
  readonly expectedRevision: number;
  readonly changes: BreakerProtectionPatchChanges;
  readonly verificationConfirmed?: boolean;
}

export interface BreakerPolicyRemovalInput {
  readonly expectedRevision: number;
}

const SOURCES: readonly BreakerRatingSource[] = [
  'PROVISIONAL_STANDARD',
  'FIELD_SURVEY',
  'MANUFACTURER',
  'CUSTOMER_DOCUMENT',
];

const PATCH_KEYS = ['ratedCurrentA', 'assertAboveA', 'clearBelowA', 'provenance'] as const;

function positive(value: unknown): value is number {
  return typeof value === 'number' && Number.isFinite(value) && value > 0 && value <= 100_000;
}

function parseRevision(value: unknown): number {
  if (!Number.isSafeInteger(value) || (value as number) < 0) {
    throw new Error('INVALID_BREAKER_REVISION');
  }
  return value as number;
}

function normalizeReference(value: unknown): string | undefined {
  if (value === undefined) return undefined;
  if (typeof value !== 'string' || value.length > 320) {
    throw new Error('INVALID_BREAKER_PROVENANCE');
  }
  const trimmed = value.trim();
  return trimmed || undefined;
}

function parseProvenanceShape(value: unknown): BreakerRatingProvenance {
  if (!value || typeof value !== 'object' || Array.isArray(value)) {
    throw new Error('INVALID_BREAKER_PROVENANCE');
  }
  const provenance = value as Record<string, unknown>;
  if (Object.keys(provenance).some((key) => !['source', 'verified', 'reference'].includes(key))) {
    throw new Error('INVALID_BREAKER_PROVENANCE');
  }
  if (
    !SOURCES.includes(provenance.source as BreakerRatingSource) ||
    typeof provenance.verified !== 'boolean'
  ) {
    throw new Error('INVALID_BREAKER_PROVENANCE');
  }
  const reference = normalizeReference(provenance.reference);
  if (provenance.source === 'PROVISIONAL_STANDARD' && provenance.verified) {
    throw new Error('PROVISIONAL_RATING_CANNOT_BE_VERIFIED');
  }
  return {
    source: provenance.source as BreakerRatingSource,
    verified: provenance.verified,
    ...(reference ? { reference } : {}),
  };
}

function requireVerifiedMutation(
  provenance: BreakerRatingProvenance,
  verificationConfirmed: unknown,
): void {
  if (provenance.source === 'PROVISIONAL_STANDARD') return;
  if (!provenance.verified || !provenance.reference) {
    throw new Error('VERIFIED_RATING_REQUIRES_EVIDENCE');
  }
  if (verificationConfirmed !== true) {
    throw new Error('VERIFIED_RATING_REQUIRES_CONFIRMATION');
  }
}

export function readBreakerRatingProvenance(value: unknown): BreakerRatingProvenance | null {
  try {
    const provenance = parseProvenanceShape(value);
    // Stored/customer-document evidence may be intentionally unverified. A non-provisional
    // source still needs a documentary reference so the fact remains traceable.
    if (provenance.source !== 'PROVISIONAL_STANDARD' && !provenance.reference) return null;
    return provenance;
  } catch {
    return null;
  }
}

export function parseBreakerProtectionInput(value: unknown): BreakerProtectionInput {
  if (!value || typeof value !== 'object' || Array.isArray(value)) {
    throw new Error('INVALID_BREAKER_LIMITS');
  }
  const body = value as Record<string, unknown>;
  if (
    Object.keys(body).some(
      (key) =>
        ![
          'ratedCurrentA',
          'assertAboveA',
          'clearBelowA',
          'provenance',
          'expectedRevision',
          'verificationConfirmed',
        ].includes(key),
    )
  ) {
    throw new Error('INVALID_BREAKER_LIMITS');
  }
  if (
    !positive(body.ratedCurrentA) ||
    !positive(body.assertAboveA) ||
    !positive(body.clearBelowA)
  ) {
    throw new Error('INVALID_BREAKER_LIMITS');
  }
  if ((body.clearBelowA as number) >= (body.assertAboveA as number)) {
    throw new Error('INVALID_BREAKER_HYSTERESIS');
  }
  if (body.verificationConfirmed !== undefined && typeof body.verificationConfirmed !== 'boolean') {
    throw new Error('INVALID_BREAKER_CONFIRMATION');
  }
  const provenance = parseProvenanceShape(body.provenance);
  requireVerifiedMutation(provenance, body.verificationConfirmed);
  return {
    ratedCurrentA: body.ratedCurrentA,
    assertAboveA: body.assertAboveA,
    clearBelowA: body.clearBelowA,
    expectedRevision: parseRevision(body.expectedRevision),
    ...(body.verificationConfirmed === true ? { verificationConfirmed: true } : {}),
    provenance,
  };
}

export function parseBreakerPolicyRemovalInput(value: unknown): BreakerPolicyRemovalInput {
  if (!value || typeof value !== 'object' || Array.isArray(value)) {
    throw new Error('INVALID_BREAKER_LIMITS');
  }
  const body = value as Record<string, unknown>;
  if (Object.keys(body).some((key) => key !== 'expectedRevision')) {
    throw new Error('INVALID_BREAKER_LIMITS');
  }
  return { expectedRevision: parseRevision(body.expectedRevision) };
}

export function parseBreakerProtectionPatchInput(value: unknown): BreakerProtectionPatchInput {
  if (!value || typeof value !== 'object' || Array.isArray(value)) {
    throw new Error('INVALID_BREAKER_LIMITS');
  }
  const body = value as Record<string, unknown>;
  if (
    Object.keys(body).some(
      (key) => !['expectedRevision', 'changes', 'verificationConfirmed'].includes(key),
    )
  ) {
    throw new Error('INVALID_BREAKER_LIMITS');
  }
  if (!body.changes || typeof body.changes !== 'object' || Array.isArray(body.changes)) {
    throw new Error('INVALID_BREAKER_LIMITS');
  }
  const rawChanges = body.changes as Record<string, unknown>;
  if (
    Object.keys(rawChanges).length === 0 ||
    Object.keys(rawChanges).some((key) => !(PATCH_KEYS as readonly string[]).includes(key))
  ) {
    throw new Error('INVALID_BREAKER_LIMITS');
  }
  if (body.verificationConfirmed !== undefined && typeof body.verificationConfirmed !== 'boolean') {
    throw new Error('INVALID_BREAKER_CONFIRMATION');
  }

  const changes: BreakerProtectionPatchChanges = {
    ...(rawChanges.ratedCurrentA !== undefined
      ? positive(rawChanges.ratedCurrentA)
        ? { ratedCurrentA: rawChanges.ratedCurrentA }
        : (() => {
            throw new Error('INVALID_BREAKER_LIMITS');
          })()
      : {}),
    ...(rawChanges.assertAboveA !== undefined
      ? positive(rawChanges.assertAboveA)
        ? { assertAboveA: rawChanges.assertAboveA }
        : (() => {
            throw new Error('INVALID_BREAKER_LIMITS');
          })()
      : {}),
    ...(rawChanges.clearBelowA !== undefined
      ? positive(rawChanges.clearBelowA)
        ? { clearBelowA: rawChanges.clearBelowA }
        : (() => {
            throw new Error('INVALID_BREAKER_LIMITS');
          })()
      : {}),
    ...(rawChanges.provenance !== undefined
      ? (() => {
          const provenance = parseProvenanceShape(rawChanges.provenance);
          requireVerifiedMutation(provenance, body.verificationConfirmed);
          return { provenance };
        })()
      : {}),
  };

  return {
    expectedRevision: parseRevision(body.expectedRevision),
    changes,
    ...(body.verificationConfirmed === true ? { verificationConfirmed: true } : {}),
  };
}

export function readBreakerProtection(
  attributes: Readonly<Record<string, unknown>> | undefined,
): BreakerProtection | null {
  const value = attributes?.breakerProtection;
  if (!value || typeof value !== 'object' || Array.isArray(value)) return null;
  const stored = value as Record<string, unknown>;
  const provenance = readBreakerRatingProvenance(stored.provenance);
  if (
    !provenance ||
    !positive(stored.ratedCurrentA) ||
    !positive(stored.assertAboveA) ||
    !positive(stored.clearBelowA) ||
    stored.clearBelowA >= stored.assertAboveA
  ) {
    return null;
  }
  return {
    ratedCurrentA: stored.ratedCurrentA,
    assertAboveA: stored.assertAboveA,
    clearBelowA: stored.clearBelowA,
    provenance,
    updatedAt: typeof stored.updatedAt === 'string' ? stored.updatedAt : '',
    updatedBy: typeof stored.updatedBy === 'string' ? stored.updatedBy : '',
  };
}

