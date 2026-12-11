import { describe, expect, it } from 'vitest';

import {
  parseBreakerPolicyRemovalInput,
  parseBreakerProtectionInput,
  parseBreakerProtectionPatchInput,
  readBreakerProtection,
} from '@/modules/power/domain/breaker-protection';

function input() {
  return {
    ratedCurrentA: 20,
    assertAboveA: 20,
    clearBelowA: 18,
    expectedRevision: 1,
    provenance: { source: 'PROVISIONAL_STANDARD', verified: false },
  };
}

describe('S01 breaker protection contract', () => {
  it('accepts a provisional rating and independent hysteresis', () => {
    expect(parseBreakerProtectionInput(input())).toMatchObject(input());
  });

  it('accepts a threshold-only versioned patch without re-declaring rating provenance', () => {
    expect(
      parseBreakerProtectionPatchInput({
        expectedRevision: 7,
        changes: { assertAboveA: 45, clearBelowA: 40 },
      }),
    ).toEqual({
      expectedRevision: 7,
      changes: { assertAboveA: 45, clearBelowA: 40 },
    });
  });

  it('accepts an explicit versioned overcurrent-policy removal request', () => {
    expect(parseBreakerPolicyRemovalInput({ expectedRevision: 7 })).toEqual({
      expectedRevision: 7,
    });
    expect(() => parseBreakerPolicyRemovalInput({ expectedRevision: 7, tamper: true })).toThrow(
      'INVALID_BREAKER_LIMITS',
    );
  });

  it('requires a non-empty partial change set', () => {
    expect(() => parseBreakerProtectionPatchInput({ expectedRevision: 7, changes: {} })).toThrow(
      'INVALID_BREAKER_LIMITS',
    );
  });

  it('rejects a rating that claims field verification without evidence', () => {
    expect(() =>
      parseBreakerProtectionInput({
        ...input(),
        provenance: { source: 'FIELD_SURVEY', verified: true },
      }),
    ).toThrow('VERIFIED_RATING_REQUIRES_EVIDENCE');
  });

  it('accepts an evidenced, verified field rating', () => {
    expect(
      parseBreakerProtectionInput({
        ...input(),
        provenance: { source: 'MANUFACTURER', verified: true, reference: 'P/N ABC-123' },
        verificationConfirmed: true,
      }).provenance.verified,
    ).toBe(true);
  });

  it('refuses verified evidence without explicit operator confirmation', () => {
    expect(() =>
      parseBreakerProtectionInput({
        ...input(),
        provenance: { source: 'MANUFACTURER', verified: true, reference: 'P/N CB-001' },
      }),
    ).toThrow('VERIFIED_RATING_REQUIRES_CONFIRMATION');
  });

  it('never certifies a provisional standard', () => {
    expect(() =>
      parseBreakerProtectionInput({
        ...input(),
        provenance: { source: 'PROVISIONAL_STANDARD', verified: true },
      }),
    ).toThrow('PROVISIONAL_RATING_CANNOT_BE_VERIFIED');
  });

  it('requires a positive nominal breaker rating', () => {
    for (const invalid of [0, -1, NaN, Infinity]) {
      expect(() => parseBreakerProtectionInput({ ...input(), ratedCurrentA: invalid })).toThrow(
        'INVALID_BREAKER_LIMITS',
      );
    }
  });

  it('rejects invalid and equal hysteresis thresholds', () => {
    expect(() => parseBreakerProtectionInput({ ...input(), clearBelowA: 20 })).toThrow(
      'INVALID_BREAKER_HYSTERESIS',
    );
    expect(() => parseBreakerProtectionInput({ ...input(), clearBelowA: 21 })).toThrow(
      'INVALID_BREAKER_HYSTERESIS',
    );
  });

  it('rejects unknown fields or stale/noninteger revisions', () => {
    expect(() => parseBreakerProtectionInput({ ...input(), tamper: true })).toThrow(
      'INVALID_BREAKER_LIMITS',
    );
    expect(() => parseBreakerProtectionInput({ ...input(), expectedRevision: 1.5 })).toThrow(
      'INVALID_BREAKER_REVISION',
    );
  });

  it('reads canonical stored attributes and rejects malformed values', () => {
    const stored = {
      ...input(),
      updatedAt: '2026-11-05T10:00:00Z',
      updatedBy: 'operator',
    };
    expect(readBreakerProtection({ breakerProtection: stored })).toMatchObject({
      ratedCurrentA: 20,
      assertAboveA: 20,
      clearBelowA: 18,
      updatedBy: 'operator',
    });
    expect(readBreakerProtection({ breakerProtection: { ratedCurrentA: '20' } })).toBeNull();
  });

  it('reads an inherited unverified customer-document rating without certifying it', () => {
    expect(
      readBreakerProtection({
        breakerProtection: {
          ratedCurrentA: 60,
          assertAboveA: 45,
          clearBelowA: 40,
          provenance: {
            source: 'CUSTOMER_DOCUMENT',
            verified: false,
            reference: 'Lista de Equipos NUEVO QDF-2-4-5 mop ver.19.11.2026.xlsx',
          },
          updatedAt: '2026-12-11T00:00:00Z',
          updatedBy: 'matthew',
        },
      }),
    ).toMatchObject({
      ratedCurrentA: 60,
      assertAboveA: 45,
      clearBelowA: 40,
      provenance: {
        source: 'CUSTOMER_DOCUMENT',
        verified: false,
      },
    });
  });
});
