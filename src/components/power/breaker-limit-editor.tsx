'use client';

import Link from 'next/link';
import { useTranslations } from 'next-intl';
import { useEffect, useRef, useState, type FormEvent } from 'react';
import type {
  BreakerProtection,
  BreakerRatingProvenance,
  BreakerRatingSource,
} from '@/modules/power/domain/breaker-protection';

interface LimitsView {
  breakerId: string;
  breakerName: string;
  panelName: string;
  revision: number;
  protection: BreakerProtection | null;
  nominalRatingA: number | null;
  nominalProvenance: BreakerRatingProvenance | null;
  policy: { assertAboveA: number; clearBelowA: number } | null;
  canEdit: boolean;
  policyEnabled: boolean | null;
}

interface Event {
  id: string;
  actorId: string;
  occurredAt: string;
  previousRevision?: number;
  revision?: number;
  changedFields?: readonly string[];
  before: BreakerProtection | null;
  after: BreakerProtection | null;
  beforePolicy: { assertAboveA: number; clearBelowA: number } | null;
  afterPolicy: { assertAboveA: number; clearBelowA: number } | null;
}

const sourceOptions: readonly BreakerRatingSource[] = [
  'PROVISIONAL_STANDARD',
  'FIELD_SURVEY',
  'MANUFACTURER',
  'CUSTOMER_DOCUMENT',
];

const provisionalProvenance: BreakerRatingProvenance = {
  source: 'PROVISIONAL_STANDARD',
  verified: false,
};

function effectiveProvenance(view: LimitsView): BreakerRatingProvenance {
  return view.protection?.provenance ?? view.nominalProvenance ?? provisionalProvenance;
}

export function BreakerLimitEditor({
  breakerId,
  view,
  x,
  y,
  onClose,
}: Readonly<{
  breakerId: string;
  view: 'limits' | 'history';
  x: number;
  y: number;
  onClose: () => void;
}>) {
  const t = useTranslations('breakerLimits');
  const tr = useTranslations('alarmRules');
  const [data, setData] = useState<LimitsView | null>(null);
  const [history, setHistory] = useState<readonly Event[]>([]);
  const [loading, setLoading] = useState(true);
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [rating, setRating] = useState('');
  const [assertAt, setAssertAt] = useState('');
  const [clearAt, setClearAt] = useState('');
  const [source, setSource] = useState<BreakerRatingSource>('PROVISIONAL_STANDARD');
  const [reference, setReference] = useState('');
  const [verified, setVerified] = useState(false);
  const [confirmEvidence, setConfirmEvidence] = useState(false);
  const titleRef = useRef<HTMLHeadingElement>(null);
  const dialogRef = useRef<HTMLElement>(null);
  const prefix = `/api/power/breakers/${encodeURIComponent(breakerId)}/limits`;

  const baselineProvenance = data ? effectiveProvenance(data) : provisionalProvenance;
  const provenanceDirty =
    data !== null &&
    (source !== baselineProvenance.source ||
      reference.trim() !== (baselineProvenance.reference ?? '') ||
      verified !== baselineProvenance.verified);

  useEffect(() => {
    const previousFocus =
      document.activeElement instanceof HTMLElement ? document.activeElement : null;
    return () => previousFocus?.focus();
  }, []);

  function handleDialogKey(event: import('react').KeyboardEvent<HTMLElement>) {
    if (event.key === 'Escape') {
      event.preventDefault();
      onClose();
      return;
    }
    if (event.key !== 'Tab') return;
    const focusable = [
      ...(dialogRef.current?.querySelectorAll<HTMLElement>(
        'button:not(:disabled), a[href], input:not(:disabled), select:not(:disabled), textarea:not(:disabled), [tabindex="0"]',
      ) ?? []),
    ].filter((item) => item.getClientRects().length > 0);
    if (!focusable.length) return;
    const first = focusable[0]!;
    const last = focusable[focusable.length - 1]!;
    if (
      event.shiftKey &&
      (document.activeElement === first || document.activeElement === titleRef.current)
    ) {
      event.preventDefault();
      last.focus();
    } else if (!event.shiftKey && document.activeElement === last) {
      event.preventDefault();
      first.focus();
    }
  }

  function loadForm(next: LimitsView) {
    const provenance = effectiveProvenance(next);
    setRating(String(next.protection?.ratedCurrentA ?? next.nominalRatingA ?? ''));
    setAssertAt(String(next.protection?.assertAboveA ?? next.policy?.assertAboveA ?? ''));
    setClearAt(String(next.protection?.clearBelowA ?? next.policy?.clearBelowA ?? ''));
    setSource(provenance.source);
    setReference(provenance.reference ?? '');
    setVerified(provenance.verified);
    setConfirmEvidence(false);
  }

  useEffect(() => {
    let cancelled = false;
    titleRef.current?.focus();
    void Promise.all([
      fetch(prefix, { cache: 'no-store' }).then(async (response) => {
        const payload = await response.json();
        if (!response.ok) throw new Error(payload.error ?? 'READ_FAILED');
        return payload as LimitsView;
      }),
      fetch(prefix + '/history', { cache: 'no-store' }).then(async (response) => {
        if (!response.ok) return { history: [] as Event[] };
        return response.json() as Promise<{ history: Event[] }>;
      }),
    ])
      .then(([next, audit]) => {
        if (cancelled) return;
        setData(next);
        setHistory(audit.history ?? []);
        loadForm(next);
      })
      .catch((caught) => {
        if (!cancelled) setError(caught instanceof Error ? caught.message : 'READ_FAILED');
      })
      .finally(() => {
        if (!cancelled) setLoading(false);
      });
    return () => {
      cancelled = true;
    };
  }, [prefix]);

  async function removePolicy() {
    if (!data?.canEdit || !data.policy || saving) return;
    if (!window.confirm(t('removePolicyConfirm'))) return;

    setSaving(true);
    setError(null);
    try {
      const response = await fetch(prefix, {
        method: 'DELETE',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ expectedRevision: data.revision }),
      });
      const payload = await response.json();
      if (!response.ok) throw new Error(payload.error ?? 'REMOVE_FAILED');

      const next = { ...(payload as LimitsView), canEdit: data.canEdit };
      setData(next);
      loadForm(next);
      const audit = await fetch(prefix + '/history', { cache: 'no-store' });
      if (audit.ok) setHistory(((await audit.json()) as { history: Event[] }).history);
    } catch (caught) {
      setError(caught instanceof Error ? caught.message : 'REMOVE_FAILED');
    } finally {
      setSaving(false);
    }
  }

  async function save(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (!data?.canEdit || saving) return;

    const nextRating = Number(rating);
    const nextAssert = Number(assertAt);
    const nextClear = Number(clearAt);
    const previousRating = data.protection?.ratedCurrentA ?? data.nominalRatingA;
    const previousAssert = data.protection?.assertAboveA ?? data.policy?.assertAboveA ?? null;
    const previousClear = data.protection?.clearBelowA ?? data.policy?.clearBelowA ?? null;
    const previousProvenance = effectiveProvenance(data);
    const nextReference = reference.trim();

    const changes: Record<string, unknown> = {};
    if (nextRating !== previousRating) changes.ratedCurrentA = nextRating;
    if (nextAssert !== previousAssert) changes.assertAboveA = nextAssert;
    if (nextClear !== previousClear) changes.clearBelowA = nextClear;

    const provenanceChanged =
      source !== previousProvenance.source ||
      nextReference !== (previousProvenance.reference ?? '') ||
      verified !== previousProvenance.verified;

    if (provenanceChanged) {
      if (source !== 'PROVISIONAL_STANDARD' && (!nextReference || !confirmEvidence)) {
        setError(t('confirmError'));
        return;
      }
      changes.provenance = {
        source,
        verified: source !== 'PROVISIONAL_STANDARD',
        ...(nextReference ? { reference: nextReference } : {}),
      };
    }

    if (Object.keys(changes).length === 0) {
      setError(null);
      return;
    }

    setSaving(true);
    setError(null);
    try {
      const response = await fetch(prefix, {
        method: 'PATCH',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          expectedRevision: data.revision,
          changes,
          ...(provenanceChanged && source !== 'PROVISIONAL_STANDARD'
            ? { verificationConfirmed: confirmEvidence }
            : {}),
        }),
      });
      const payload = await response.json();
      if (!response.ok) throw new Error(payload.error ?? 'SAVE_FAILED');

      const next = { ...(payload as LimitsView), canEdit: data.canEdit };
      setData(next);
      loadForm(next);
      const audit = await fetch(prefix + '/history', { cache: 'no-store' });
      if (audit.ok) setHistory(((await audit.json()) as { history: Event[] }).history);
    } catch (caught) {
      setError(caught instanceof Error ? caught.message : 'SAVE_FAILED');
    } finally {
      setSaving(false);
    }
  }

  return (
    <div
      className="sm-breaker-limit-popover-layer"
      role="presentation"
      onMouseDown={(event) => {
        if (event.target === event.currentTarget) onClose();
      }}
    >
      <section
        ref={dialogRef}
        className="sm-breaker-limit-dialog"
        role="dialog"
        aria-modal="false"
        aria-label={view === 'history' ? t('history') : t('title')}
        data-view={view}
        style={{ left: x, top: y }}
        onKeyDown={handleDialogKey}
      >
        <header className="sm-breaker-limit-header">
          <div>
            <h2 ref={titleRef} tabIndex={-1}>
              {view === 'history' ? t('history') : t('title')}
            </h2>
            <small>{data ? `${data.panelName} · ${data.breakerName}` : breakerId}</small>
          </div>
          <div className="sm-breaker-limit-actions">
            <Link
              href={'/alarms/rules?breakerId=' + encodeURIComponent(breakerId)}
              title={tr('configureBreakerAlarmRules')}
            >
              {tr('alarmRules')}
            </Link>
            <button type="button" onClick={onClose} aria-label={t('close')}>
              ✕
            </button>
          </div>
        </header>
        {loading ? (
          <p>{t('loading')}</p>
        ) : error && !data ? (
          <p role="alert">{error}</p>
        ) : data ? (
          <>
            {view === 'limits' ? (
              <>
                <div className="sm-breaker-limit-status" aria-label={t('statusLabel')}>
                  <span>
                    {data.policyEnabled === false
                      ? t('policyDisabledShort')
                      : data.policyEnabled === null
                        ? t('policyNewShort')
                        : t('policyActiveShort')}
                  </span>
                  <span data-tone={verified ? 'verified' : 'provisional'}>
                    {verified ? t('verifiedShort') : t('provisionalShort')}
                  </span>
                </div>
                <form onSubmit={save} className="sm-breaker-limit-form">
                  <label>
                    {t('rating')}
                    <input
                      type="number"
                      min="0.001"
                      max="100000"
                      step="any"
                      required
                      value={rating}
                      disabled={!data.canEdit || saving}
                      onChange={(event) => setRating(event.target.value)}
                    />
                  </label>
                  <label>
                    {t('assert')}
                    <input
                      type="number"
                      min="0.001"
                      max="100000"
                      step="any"
                      required
                      value={assertAt}
                      disabled={!data.canEdit || saving}
                      onChange={(event) => setAssertAt(event.target.value)}
                    />
                  </label>
                  <label>
                    {t('clear')}
                    <input
                      type="number"
                      min="0.001"
                      max="100000"
                      step="any"
                      required
                      value={clearAt}
                      disabled={!data.canEdit || saving}
                      onChange={(event) => setClearAt(event.target.value)}
                    />
                  </label>
                  <label>
                    {t('provenance')}
                    <select
                      value={source}
                      disabled={!data.canEdit || saving}
                      onChange={(event) => {
                        const next = event.target.value as BreakerRatingSource;
                        setSource(next);
                        setVerified(next !== 'PROVISIONAL_STANDARD');
                        setConfirmEvidence(false);
                      }}
                    >
                      {sourceOptions.map((option) => (
                        <option key={option} value={option}>
                          {t(`sources.${option}`)}
                        </option>
                      ))}
                    </select>
                  </label>
                  {source !== 'PROVISIONAL_STANDARD' ? (
                    <>
                      <label>
                        {t('reference')}
                        <input
                          type="text"
                          maxLength={320}
                          value={reference}
                          required
                          disabled={!data.canEdit || saving}
                          onChange={(event) => {
                            setReference(event.target.value);
                            setConfirmEvidence(false);
                          }}
                        />
                      </label>
                      {provenanceDirty ? (
                        <label className="sm-breaker-confirm-evidence">
                          <input
                            type="checkbox"
                            checked={confirmEvidence}
                            disabled={!data.canEdit || saving}
                            onChange={(event) => setConfirmEvidence(event.target.checked)}
                          />
                          {t('confirm')}
                        </label>
                      ) : null}
                    </>
                  ) : null}
                  {error ? <p role="alert">{error}</p> : null}
                  {data.canEdit ? (
                    <>
                      <button type="submit" disabled={saving || !rating || !assertAt || !clearAt}>
                        {saving ? t('saving') : t('save')}
                      </button>
                      {data.policy ? (
                        <button
                          type="button"
                          className="sm-breaker-remove-policy"
                          disabled={saving}
                          onClick={() => void removePolicy()}
                        >
                          {t('removePolicy')}
                        </button>
                      ) : null}
                    </>
                  ) : (
                    <p>{t('readOnly')}</p>
                  )}
                </form>
              </>
            ) : (
              <section className="sm-breaker-limit-audit" aria-label={t('historyLabel')}>
                <h3>{t('history')}</h3>
                {history.length ? (
                  <ul>
                    {history.map((entry) => (
                      <li key={entry.id}>
                        <time dateTime={entry.occurredAt}>{entry.occurredAt}</time> ·{' '}
                        {entry.actorId}
                        <div>
                          {t('ratingChange', {
                            before: entry.before?.ratedCurrentA ?? t('unset'),
                            after:
                              entry.after?.ratedCurrentA ??
                              entry.before?.ratedCurrentA ??
                              t('unset'),
                          })}
                        </div>
                        <div>
                          {t('assertChange', {
                            before:
                              entry.beforePolicy?.assertAboveA ??
                              entry.before?.assertAboveA ??
                              t('unset'),
                            after: entry.after?.assertAboveA ?? t('unset'),
                          })}
                        </div>
                        <div>
                          {t('clearChange', {
                            before:
                              entry.beforePolicy?.clearBelowA ??
                              entry.before?.clearBelowA ??
                              t('unset'),
                            after: entry.after?.clearBelowA ?? t('unset'),
                          })}
                        </div>
                      </li>
                    ))}
                  </ul>
                ) : (
                  <p>{t('empty')}</p>
                )}
              </section>
            )}
          </>
        ) : null}
      </section>
    </div>
  );
}

