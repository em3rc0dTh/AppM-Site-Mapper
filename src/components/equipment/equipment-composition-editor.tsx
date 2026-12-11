'use client';

import Link from 'next/link';
import { useTranslations } from 'next-intl';
import { PhysicalEquipmentDiagram } from './physical-equipment-diagram';
import { PanelCommissioning } from '@/components/telemetry/panel-commissioning';
import { useMemo, useState, type FormEvent } from 'react';
import { useRouter } from 'next/navigation';
import { DeleteEntityControl } from '@/components/topology/delete-entity-control';
import { useTelemetryStream } from '@/components/telemetry/use-bdfb-telemetry';
import { compositionBreakerTelemetry } from '@/modules/telemetry/domain/composition-breaker-telemetry';
import {
  activeCurrentCalibration,
  adjustmentPercent,
} from '@/modules/telemetry/domain/measurement-calibration';

import type {
  EquipmentChildMode,
  EquipmentNode,
  EquipmentType,
} from '@/modules/topology/domain/entities';
import { EQUIPMENT_TYPES } from '@/modules/topology/domain/type-parsers';
import { allowedChildEquipmentTypes, canInstallChildType } from './allowed-child-equipment-types';
import {
  guidedDefaultEquipmentType,
  guidedEquipmentCreationProfile,
} from './guided-equipment-creation';
import { DEFAULT_EQUIPMENT_PRESENTATION } from '@/modules/topology/domain/equipment-presentation';
import type { CompositionBreakerBinding } from '@/modules/telemetry/domain/composition-breaker-telemetry';
import type { PortConnectionView } from '@/modules/power/domain/port-connection-view';

function label(type: EquipmentType): string {
  return type.replaceAll('_', ' ');
}

function aliasesFromForm(value: FormDataEntryValue | null): string[] {
  return [
    ...new Set(
      String(value ?? '')
        .split(/[\n,]/)
        .map((alias) => alias.trim())
        .filter(Boolean),
    ),
  ];
}

export function EquipmentCompositionEditor({
  equipment,
  childEquipment,
  familyEquipment,
  canWrite,
  canDelete,
  canWritePower,
  canReadTelemetry = false,
  breakerTelemetryBindings = [],
  portConnections = [],
}: Readonly<{
  equipment: EquipmentNode;
  childEquipment: readonly EquipmentNode[];
  familyEquipment: readonly EquipmentNode[];
  canWrite: boolean;
  canDelete: boolean;
  canWritePower: boolean;
  canReadTelemetry?: boolean;
  breakerTelemetryBindings?: readonly CompositionBreakerBinding[];
  portConnections?: readonly PortConnectionView[];
}>) {
  const t = useTranslations('equipmentEditor');
  const router = useRouter();
  const byId = useMemo(
    () => new Map(childEquipment.map((child) => [child.id, child])),
    [childEquipment],
  );
  const [composerOpen, setComposerOpen] = useState(false);
  const [showFullComposition, setShowFullComposition] = useState(false);
  const [showPositionEditor, setShowPositionEditor] = useState(false);
  const [configurationOpen, setConfigurationOpen] = useState(false);
  const [configurationType, setConfigurationType] = useState<EquipmentType>(
    equipment.equipmentType,
  );
  const [configurationMode, setConfigurationMode] = useState<EquipmentChildMode>(
    equipment.childMode,
  );
  const [layoutDirection, setLayoutDirection] = useState<'ROW' | 'COLUMN'>(
    equipment.presentation?.direction ?? 'ROW',
  );
  const [maxPerLine, setMaxPerLine] = useState(
    equipment.presentation?.maxPerLine?.toString() ?? 'auto',
  );
  const [childrenVisibility, setChildrenVisibility] = useState<'AUTO' | 'INLINE' | 'SUMMARY'>(
    equipment.presentation?.childrenVisibility ?? 'AUTO',
  );
  const [targetSlot, setTargetSlot] = useState<number | null>(null);
  const [oneOffChildMode, setOneOffChildMode] = useState<EquipmentChildMode>('DYNAMIC');
  const [oneOffType, setOneOffType] = useState<EquipmentType>('CUSTOM');
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const activeCalibration = activeCurrentCalibration(equipment);
  const [currentAdjustment, setCurrentAdjustment] = useState(
    adjustmentPercent(activeCalibration?.factor ?? 1).toFixed(2),
  );
  const { samples: calibrationSamples, now: calibrationNow } = useTelemetryStream(
    canReadTelemetry && equipment.equipmentType === 'CIRCUIT_BREAKER',
  );
  const calibrationReading = useMemo(
    () =>
      equipment.equipmentType === 'CIRCUIT_BREAKER' && canReadTelemetry
        ? compositionBreakerTelemetry(
            equipment.id,
            equipment.deviceId,
            calibrationSamples,
            breakerTelemetryBindings,
            calibrationNow,
          )
        : undefined,
    [
      equipment.equipmentType,
      equipment.id,
      equipment.deviceId,
      canReadTelemetry,
      calibrationSamples,
      breakerTelemetryBindings,
      calibrationNow,
    ],
  );
  const rawCurrentA = calibrationReading?.rawCurrentA ?? calibrationReading?.currentA;
  const adjustmentValue = Number(currentAdjustment);
  const previewCurrentA =
    rawCurrentA !== undefined && Number.isFinite(adjustmentValue)
      ? rawCurrentA * (1 + adjustmentValue / 100)
      : undefined;

  const allowed = equipment.template?.allowedChildTypes ?? [];
  const permissibleChildTypes = allowedChildEquipmentTypes(allowed);
  const availableSlots =
    equipment.childMode === 'POSITIONAL'
      ? equipment.children.flatMap((childId, index) => (childId === null ? [index] : []))
      : [];

  const isActive = equipment.lifecycle === 'ACTIVE';

  function compositionFromForm(form: FormData) {
    const direction = form.get('presentationDirection');
    const maxPerLine = form.get('presentationMaxPerLine');
    const visibility = form.get('presentationVisibility');
    return {
      direction: direction === 'COLUMN' ? ('COLUMN' as const) : ('ROW' as const),
      maxPerLine:
        maxPerLine === null || maxPerLine === '' || maxPerLine === 'auto'
          ? null
          : Number(maxPerLine),
      childrenVisibility:
        visibility === 'INLINE' || visibility === 'SUMMARY'
          ? visibility
          : ('AUTO' as const),
    };
  }

  function telemetryPrefixField(defaultValue = '') {
    return (
      <label>
        {t('rawMqtt')}
        <input
          name="telemetryPointPrefix"
          defaultValue={defaultValue}
          maxLength={80}
          pattern="[A-Za-z0-9]+(_[A-Za-z0-9]+)*"
          placeholder={t('prefixExample')}
          title={t('rawMqtt')}
        />
        <small>{t('pointPrefixHelp')}</small>
      </label>
    );
  }

  function openComposer(slot: number | null) {
    const nextType = guidedDefaultEquipmentType(permissibleChildTypes);
    const profile = guidedEquipmentCreationProfile(nextType);
    setTargetSlot(slot);
    setOneOffType(nextType);
    setOneOffChildMode(profile.childMode);
    setComposerOpen(true);
    setError('');
  }

  async function configureEquipment(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const form = new FormData(event.currentTarget);
    setBusy(true);
    setError('');
    try {
      const response = await fetch('/api/topology/' + encodeURIComponent(equipment.id), {
        method: 'PATCH',
        headers: { 'content-type': 'application/json' },
        body: JSON.stringify({
          action: 'configure-equipment',
          equipmentType: configurationType,
          childMode: configurationMode,
          presentation: guidedEquipmentCreationProfile(configurationType).supportsPresentationLayout
            ? {
                direction: layoutDirection,
                maxPerLine: maxPerLine === 'auto' ? null : Number(maxPerLine),
                childrenVisibility,
              }
            : DEFAULT_EQUIPMENT_PRESENTATION,
          childCapacity:
            configurationMode === 'POSITIONAL' ? Number(form.get('childCapacity')) : undefined,
          telemetryPointPrefix: String(form.get('telemetryPointPrefix') ?? ''),
          serialNumber: String(form.get('serialNumber') ?? '') || null,
          partNumber: String(form.get('partNumber') ?? '') || null,
          aliases: aliasesFromForm(form.get('aliases')),
          manufacturer: String(form.get('manufacturer') ?? '') || null,
          model: String(form.get('model') ?? '') || null,
          currentAdjustmentPercent:
            equipment.equipmentType === 'CIRCUIT_BREAKER' ? Number(currentAdjustment) : undefined,
        }),
      });
      await response.json();
      if (!response.ok) throw new Error(t('configureFailed'));
      setConfigurationOpen(false);
      router.refresh();
    } catch {
      setError(t('configureFailed'));
    } finally {
      setBusy(false);
    }
  }

  async function createOneOff(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const form = new FormData(event.currentTarget);
    const type = oneOffType;
    if (!canInstallChildType(allowed, type)) {
      setError(t('incompatibleChildType', { types: allowed.map(label).join(', ') }));
      return;
    }
    const profile = guidedEquipmentCreationProfile(type);
    const childMode = profile.configurableChildMode ? oneOffChildMode : profile.childMode;
    setBusy(true);
    setError('');
    try {
      const response = await fetch('/api/topology', {
        method: 'POST',
        headers: { 'content-type': 'application/json' },
        body: JSON.stringify({
          kind: 'EQUIPMENT',
          presentation: compositionFromForm(form),
          parentId: equipment.id,
          ...(targetSlot === null ? {} : { parentSlotIndex: targetSlot }),
          name: String(form.get('name') ?? ''),
          serialNumber: String(form.get('serialNumber') ?? ''),
          partNumber: String(form.get('partNumber') ?? ''),
          aliases: aliasesFromForm(form.get('aliases')),
          manufacturer: String(form.get('manufacturer') ?? ''),
          model: String(form.get('model') ?? ''),
          category: String(form.get('category') ?? ''),
          equipmentType: String(form.get('equipmentType') ?? 'CUSTOM'),
          childMode,
          childCapacity: childMode === 'POSITIONAL' ? Number(form.get('childCapacity')) : undefined,
          telemetryPointPrefix: String(form.get('telemetryPointPrefix') ?? ''),
        }),
      });
      await response.json();
      if (!response.ok) throw new Error(t('createFailed'));
      setComposerOpen(false);
      router.refresh();
    } catch {
      setError(t('createFailed'));
    } finally {
      setBusy(false);
    }
  }

  async function moveChild(childId: string, slotIndex: number) {
    setBusy(true);
    setError('');
    try {
      const response = await fetch('/api/topology/' + encodeURIComponent(childId), {
        method: 'PATCH',
        headers: { 'content-type': 'application/json' },
        body: JSON.stringify({
          action: 'move',
          parentId: equipment.id,
          slotIndex,
        }),
      });
      await response.json();
      if (!response.ok) throw new Error(t('moveFailed'));
      router.refresh();
    } catch {
      setError(t('moveFailed'));
    } finally {
      setBusy(false);
    }
  }

  async function detachChild(childId: string) {
    setBusy(true);
    setError('');
    try {
      const response = await fetch('/api/topology/' + encodeURIComponent(childId), {
        method: 'PATCH',
        headers: { 'content-type': 'application/json' },
        body: JSON.stringify({
          action: 'move',
          parentId: equipment.deviceId,
        }),
      });
      await response.json();
      if (!response.ok) throw new Error(t('detachFailed'));
      router.refresh();
    } catch {
      setError(t('detachFailed'));
    } finally {
      setBusy(false);
    }
  }

  const configurationProfile = guidedEquipmentCreationProfile(configurationType);
  const guidedProfile = guidedEquipmentCreationProfile(oneOffType);
  const visibleCount = equipment.children.length;
  const displayPolicy = equipment.presentation?.childrenVisibility ?? 'AUTO';
  const summary =
    !showFullComposition &&
    visibleCount > 4 &&
    (displayPolicy === 'AUTO' || displayPolicy === 'SUMMARY');
  const lineLimit = equipment.presentation?.maxPerLine ?? visibleCount;
  const itemCount = Math.max(1, Math.min(visibleCount || 1, lineLimit));
  const compositionStyle = {
    display: 'grid',
    gridTemplateColumns:
      equipment.presentation?.direction === 'COLUMN'
        ? 'repeat(auto-fit, minmax(min(100%, 180px), 1fr))'
        : `repeat(${itemCount}, minmax(0, 1fr))`,
    gridAutoFlow: equipment.presentation?.direction === 'COLUMN' ? 'column' : 'row',
    ...(equipment.presentation?.direction === 'COLUMN'
      ? { gridTemplateRows: `repeat(${itemCount}, auto)` }
      : {}),
    maxWidth: '100%',
  };
  return (
    <section className="equipment-composition">
      <header className="equipment-composition-header">
        <div>
          <span>{t('physical')}</span>
          <h2>{equipment.name}</h2>
          <small>
            {label(equipment.equipmentType)} ·{' '}
            {equipment.lifecycle === 'ACTIVE' ? t('statusActive') : t('statusArchived')} ·{' '}
            {equipment.childMode === 'POSITIONAL'
              ? t('slotsCount', { count: equipment.children.length })
              : t('childrenCount', { count: equipment.children.length })}
          </small>
        </div>
        <div className="equipment-composition-policy">
          {canWrite ? (
            <div className="equipment-lifecycle-actions">
              {isActive ? (
                <>
                  <button
                    type="button"
                    onClick={() => {
                      const profile = guidedEquipmentCreationProfile(equipment.equipmentType);
                      setConfigurationType(equipment.equipmentType);
                      setConfigurationMode(
                        profile.configurableChildMode ? equipment.childMode : profile.childMode,
                      );
                      setLayoutDirection(equipment.presentation?.direction ?? 'ROW');
                      setMaxPerLine(equipment.presentation?.maxPerLine?.toString() ?? 'auto');
                      setChildrenVisibility(equipment.presentation?.childrenVisibility ?? 'AUTO');
                      setCurrentAdjustment(
                        adjustmentPercent(activeCurrentCalibration(equipment)?.factor ?? 1).toFixed(
                          2,
                        ),
                      );
                      setConfigurationOpen((value) => !value);
                    }}
                  >
                    {t('configure')}
                  </button>
                </>
              ) : null}
            </div>
          ) : null}
          {canDelete && isActive ? (
            <DeleteEntityControl id={equipment.id} name={equipment.name} />
          ) : null}
        </div>
      </header>
      {isActive && configurationOpen ? (
        <form className="equipment-configuration-form" onSubmit={configureEquipment}>
          <p className="equipment-configuration-allowed">
            {allowed.length ? t('allowed', { types: allowed.map(label).join(', ') }) : t('anyType')}
          </p>
          <label>
            {t('equipmentType')}
            <select
              name="equipmentType"
              value={configurationType}
              onChange={(event) => {
                const nextType = event.target.value as EquipmentType;
                const profile = guidedEquipmentCreationProfile(nextType);
                setConfigurationType(nextType);
                if (!profile.configurableChildMode) setConfigurationMode(profile.childMode);
              }}
            >
              {EQUIPMENT_TYPES.map((type) => (
                <option key={type} value={type}>
                  {label(type)}
                </option>
              ))}
            </select>
          </label>
          <label>
            {t('mk1_serial_number_s_n')}{' '}
            <input
              name="serialNumber"
              maxLength={120}
              defaultValue={equipment.serialNumber ?? ''}
            />
          </label>
          <label>
            {t('mk1_part_number_p_n')}{' '}
            <input name="partNumber" maxLength={120} defaultValue={equipment.partNumber ?? ''} />
          </label>
          <label>
            {t('mk1_aliases')}{' '}
            <textarea
              name="aliases"
              maxLength={1200}
              defaultValue={(equipment.aliases ?? []).join('\n')}
              placeholder={t('mk1_one_per_line_or_comma_separated')}
            />
          </label>
          <label>
            {t('mk1_manufacturer')}{' '}
            <input
              name="manufacturer"
              maxLength={120}
              defaultValue={equipment.manufacturer ?? ''}
            />
          </label>
          <label>
            {t('mk1_model')}{' '}
            <input name="model" maxLength={120} defaultValue={equipment.model ?? ''} />
          </label>
          {equipment.equipmentType === 'CIRCUIT_BREAKER' ? (
            <fieldset>
              <legend>{t('currentCalibration')}</legend>
              <label>
                {t('currentAdjustment')}
                <input
                  name="currentAdjustmentPercent"
                  type="number"
                  min="-99"
                  max="100"
                  step="0.01"
                  value={currentAdjustment}
                  onChange={(event) => setCurrentAdjustment(event.target.value)}
                  required
                />
              </label>
              <small>
                {t('equivalentFactor', {
                  factor: Number.isFinite(adjustmentValue)
                    ? (1 + adjustmentValue / 100).toFixed(4)
                    : '—',
                })}
              </small>
              {rawCurrentA !== undefined && previewCurrentA !== undefined ? (
                <small>
                  {t('currentPreview', {
                    raw: rawCurrentA.toFixed(2),
                    result: previewCurrentA.toFixed(2),
                  })}
                </small>
              ) : (
                <small>{t('currentPreviewUnavailable')}</small>
              )}
            </fieldset>
          ) : null}
          {configurationProfile.configurableChildMode ? (
            <label>
              {t('childMode')}
              <select
                name="childMode"
                value={configurationMode}
                onChange={(event) =>
                  setConfigurationMode(event.target.value as EquipmentChildMode)
                }
              >
                <option value="DYNAMIC">{t('dynamic')}</option>
                <option value="POSITIONAL">{t('positional')}</option>
              </select>
            </label>
          ) : null}
          {configurationProfile.supportsPresentationLayout &&
          configurationMode === 'POSITIONAL' ? (
            <label>
              {t('childSlots')}
              <input
                name="childCapacity"
                type="number"
                min="1"
                max="256"
                required
                defaultValue={
                  equipment.childMode === 'POSITIONAL'
                    ? equipment.children.length
                    : Math.max(1, equipment.children.length)
                }
              />
            </label>
          ) : null}
          {configurationProfile.supportsTelemetryPrefix &&
          configurationMode === 'POSITIONAL'
            ? telemetryPrefixField(equipment.telemetryPointPrefix ?? '')
            : null}
          {configurationProfile.supportsPresentationLayout ? (
            <>
              <label>
                {t('direction')}
                <select
                  value={layoutDirection}
                  onChange={(event) =>
                    setLayoutDirection(event.target.value as 'ROW' | 'COLUMN')
                  }
                >
                  <option value="ROW">{t('row')}</option>
                  <option value="COLUMN">{t('column')}</option>
                </select>
              </label>
              <label>
                {t('maxPerLine')}
                <select value={maxPerLine} onChange={(event) => setMaxPerLine(event.target.value)}>
                  <option value="auto">{t('auto')}</option>
                  {Array.from({ length: 256 }, (_, index) => index + 1).map((amount) => (
                    <option key={amount} value={amount}>
                      {amount}
                    </option>
                  ))}
                </select>
              </label>
              <label>
                {t('childDisplay')}
                <select
                  value={childrenVisibility}
                  onChange={(event) =>
                    setChildrenVisibility(event.target.value as 'AUTO' | 'INLINE' | 'SUMMARY')
                  }
                >
                  <option value="AUTO">{t('auto')}</option>
                  <option value="INLINE">{t('inline')}</option>
                  <option value="SUMMARY">{t('summary')}</option>
                </select>
              </label>
            </>
          ) : null}
          <button type="submit" disabled={busy}>
            {busy ? t('saving') : t('save')}
          </button>
        </form>
      ) : null}

      <PhysicalEquipmentDiagram
        root={equipment}
        equipment={familyEquipment}
        canWritePower={canWritePower}
        canReadTelemetry={canReadTelemetry}
        breakerTelemetryBindings={breakerTelemetryBindings}
        portConnections={portConnections}
        onAdd={canWrite && isActive ? openComposer : undefined}
      />
      {canReadTelemetry &&
      equipment.equipmentType === 'PANEL' &&
      equipment.childMode === 'POSITIONAL' &&
      equipment.telemetryPointPrefix &&
      equipment.serialNumber ? (
        <PanelCommissioning panelId={equipment.id} canWrite={canWrite} />
      ) : null}
      <div className="equipment-composition-workbench-actions">
        {canWrite && isActive && equipment.childMode === 'DYNAMIC' && (
          <button type="button" onClick={() => openComposer(null)}>
            {t('add')}
          </button>
        )}
        <button type="button" onClick={() => setShowPositionEditor((value) => !value)}>
          {equipment.childMode === 'POSITIONAL'
            ? showPositionEditor
              ? t('hidePosition')
              : t('managePosition')
            : showPositionEditor
              ? t('hideChildren')
              : t('manageChildren')}
        </button>
      </div>
      {showPositionEditor ? (
        <>
          {showFullComposition && visibleCount > 4 ? (
            <button type="button" onClick={() => setShowFullComposition(false)}>
              {t('back')}
            </button>
          ) : null}
          {summary ? (
            <div className="equipment-slot-grid">
              <article className="equipment-slot">
                <strong>
                  {t('occupied', {
                    occupied: equipment.children.filter(Boolean).length,
                    total: visibleCount,
                  })}
                </strong>
                <p>{t('large')}</p>
                <button type="button" onClick={() => setShowFullComposition(true)}>
                  {t('explore')}
                </button>
              </article>
            </div>
          ) : equipment.childMode === 'POSITIONAL' ? (
            <div className="equipment-slot-grid" style={compositionStyle}>
              {equipment.children.map((childId, index) => {
                const child = childId ? byId.get(childId) : undefined;
                return (
                  <article
                    className={'equipment-slot ' + (childId ? 'is-occupied' : 'is-available')}
                    key={String(index)}
                  >
                    <header>
                      <span>{t('position', { position: String(index + 1).padStart(2, '0') })}</span>
                      <b>{childId ? t('occupiedStatus') : t('available')}</b>
                    </header>
                    {child ? (
                      <>
                        <Link href={'/device/' + encodeURIComponent(child.id)}>
                          <strong>{child.name}</strong>
                          <small>{label(child.equipmentType)}</small>
                        </Link>
                        {canWrite ? (
                          <div className="equipment-slot-actions">
                            {availableSlots.length ? (
                              <select
                                aria-label={t('moveToSlot', { name: child.name })}
                                defaultValue=""
                                disabled={busy}
                                onChange={(event) => {
                                  const value = event.target.value;
                                  if (value) void moveChild(child.id, Number(value));
                                  event.currentTarget.value = '';
                                }}
                              >
                                <option value="">{t('moveTo')}</option>
                                {availableSlots.map((slot) => (
                                  <option key={slot} value={slot}>
                                    {t('positionOption', {
                                      position: String(slot + 1).padStart(2, '0'),
                                    })}
                                  </option>
                                ))}
                              </select>
                            ) : null}
                            <button
                              type="button"
                              disabled={busy}
                              onClick={() => void detachChild(child.id)}
                            >
                              {t('detach')}
                            </button>
                          </div>
                        ) : null}
                      </>
                    ) : childId ? (
                      <div className="equipment-slot-missing">
                        <strong>{t('reference')}</strong>
                        <small>{childId}</small>
                      </div>
                    ) : canWrite && isActive ? (
                      <button type="button" onClick={() => openComposer(index)}>
                        {t('add')}
                      </button>
                    ) : (
                      <span>{t('empty')}</span>
                    )}
                  </article>
                );
              })}
            </div>
          ) : (
            <div className="equipment-dynamic-list">
              {equipment.children.length ? (
                equipment.children.map((childId) => {
                  if (!childId) return null;
                  const child = byId.get(childId);
                  return child ? (
                    <article key={child.id}>
                      <Link href={'/device/' + encodeURIComponent(child.id)}>
                        <strong>{child.name}</strong>
                        <small>{label(child.equipmentType)}</small>
                      </Link>
                      {canWrite ? (
                        <button
                          type="button"
                          disabled={busy}
                          onClick={() => void detachChild(child.id)}
                        >
                          {t('detach')}
                        </button>
                      ) : null}
                    </article>
                  ) : (
                    <article key={childId} className="equipment-slot-missing">
                      <strong>{t('reference')}</strong>
                      <small>{childId}</small>
                    </article>
                  );
                })
              ) : (
                <p>{t('none')}</p>
              )}
              {canWrite && isActive ? (
                <button type="button" onClick={() => openComposer(null)}>
                  {t('add')}
                </button>
              ) : null}
            </div>
          )}
        </>
      ) : null}

      {isActive && composerOpen ? (
        <div className="equipment-composer">
          <header>
            <div>
              <strong>
                {t('addChild')}
                {targetSlot === null
                  ? ''
                  : t('positionSuffix', { position: String(targetSlot + 1).padStart(2, '0') })}
              </strong>
              <small>{t('parent', { name: equipment.name })}</small>
            </div>
            <button type="button" onClick={() => setComposerOpen(false)} aria-label={t('close')}>
              ×
            </button>
          </header>

          <form onSubmit={createOneOff}>
            <label>
              {t('nameLabel')}
              <input name="name" required maxLength={120} />
            </label>
            <label>
              {t('equipmentType')}
              <select
                name="equipmentType"
                value={oneOffType}
                onChange={(event) => {
                  const nextType = event.target.value as EquipmentType;
                  const profile = guidedEquipmentCreationProfile(nextType);
                  setOneOffType(nextType);
                  setOneOffChildMode(profile.childMode);
                }}
              >
                {permissibleChildTypes.map((type) => (
                  <option key={type} value={type}>
                    {label(type)}
                  </option>
                ))}
              </select>
            </label>

            {guidedProfile.configurableChildMode ? (
              <label>
                {t('childMode')}
                <select
                  name="childMode"
                  value={oneOffChildMode}
                  onChange={(event) =>
                    setOneOffChildMode(event.target.value as EquipmentChildMode)
                  }
                >
                  <option value="DYNAMIC">{t('dynamic')}</option>
                  <option value="POSITIONAL">{t('positionalShort')}</option>
                </select>
              </label>
            ) : null}

            {(guidedProfile.requiresChildCapacity ||
              (guidedProfile.configurableChildMode && oneOffChildMode === 'POSITIONAL')) ? (
              <label>
                {t('childSlots')}
                <input
                  name="childCapacity"
                  type="number"
                  min="1"
                  max="256"
                  required
                  placeholder={t('positionsPlaceholder')}
                />
              </label>
            ) : null}

            {guidedProfile.supportsTelemetryPrefix &&
            (guidedProfile.childMode === 'POSITIONAL' ||
              (guidedProfile.configurableChildMode && oneOffChildMode === 'POSITIONAL'))
              ? telemetryPrefixField()
              : null}

            {guidedProfile.identityFields.length ? (
              <details>
                <summary>{t('additionalIdentification')}</summary>
                {guidedProfile.identityFields.includes('serialNumber') ? (
                  <label>
                    {t('serial')}
                    <input name="serialNumber" maxLength={120} />
                  </label>
                ) : null}
                {guidedProfile.identityFields.includes('partNumber') ? (
                  <label>
                    {t('mk1_part_number_p_n')} <input name="partNumber" maxLength={120} />
                  </label>
                ) : null}
                {guidedProfile.identityFields.includes('aliases') ? (
                  <label>
                    {t('mk1_aliases')}{' '}
                    <textarea
                      name="aliases"
                      maxLength={1200}
                      placeholder={t('mk1_one_per_line_or_comma_separated')}
                    />
                  </label>
                ) : null}
                {guidedProfile.identityFields.includes('manufacturer') ? (
                  <label>
                    {t('mk1_manufacturer')} <input name="manufacturer" maxLength={120} />
                  </label>
                ) : null}
                {guidedProfile.identityFields.includes('model') ? (
                  <label>
                    {t('mk1_model')} <input name="model" maxLength={120} />
                  </label>
                ) : null}
                {guidedProfile.identityFields.includes('category') ? (
                  <label>
                    {t('category')}
                    <input name="category" maxLength={120} />
                  </label>
                ) : null}
              </details>
            ) : null}

            <button type="submit" disabled={busy}>
              {busy ? t('creating') : t('create')}
            </button>
          </form>

          {error ? <p role="alert">{error}</p> : null}
        </div>
      ) : null}

      {!composerOpen && error ? (
        <p className="form-error" role="alert">
          {error}
        </p>
      ) : null}
    </section>
  );
}
