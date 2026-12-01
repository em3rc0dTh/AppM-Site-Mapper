import type { EquipmentNode } from '@/modules/topology/domain/entities';
import type {
  BreakerTelemetryReading,
  TelemetryMetricValue,
  TelemetrySample,
} from '@/modules/telemetry/domain/entities';

export interface ActiveCurrentCalibration {
  readonly version: string;
  readonly factor: number;
  readonly validFrom: string;
}

export function activeCurrentCalibration(
  equipment: EquipmentNode | undefined,
): ActiveCurrentCalibration | null {
  if (!equipment || equipment.equipmentType !== 'CIRCUIT_BREAKER') return null;
  const active = equipment.currentCalibration?.versions.filter(
    (version) => version.status === 'ACTIVE',
  ) ?? [];
  if (active.length !== 1) return null;
  const calibration = active[0]!;
  if (!Number.isFinite(calibration.factor) || calibration.factor <= 0) return null;
  return {
    version: calibration.version,
    factor: calibration.factor,
    validFrom: calibration.validFrom,
  };
}

export function adjustmentPercent(factor: number): number {
  return (factor - 1) * 100;
}

export function applyCurrentCalibrationToMetric(
  metric: TelemetryMetricValue | undefined,
  calibration: ActiveCurrentCalibration | null,
): TelemetryMetricValue | undefined {
  if (!metric || !calibration) return metric;
  const rawValue = metric.rawValue ?? metric.value;
  const value = rawValue * calibration.factor;
  if (!Number.isFinite(value)) return metric;
  return {
    ...metric,
    value,
    rawValue,
    calibrationFactor: calibration.factor,
    calibrationVersion: calibration.version,
  };
}

export function applyCurrentCalibrationToBreakerReadings(
  readings: readonly BreakerTelemetryReading[],
  equipmentById: ReadonlyMap<string, EquipmentNode>,
): readonly BreakerTelemetryReading[] {
  return readings.map((reading) => {
    const currentA = applyCurrentCalibrationToMetric(
      reading.metrics.currentA,
      activeCurrentCalibration(equipmentById.get(reading.breakerId)),
    );
    if (currentA === reading.metrics.currentA) return reading;
    return {
      ...reading,
      metrics: {
        ...reading.metrics,
        ...(currentA ? { currentA } : {}),
      },
    };
  });
}

function calibratedReportedCurrent(
  raw: unknown,
  calibration: ActiveCurrentCalibration | null,
): unknown {
  if (!calibration || !raw || typeof raw !== 'object' || Array.isArray(raw)) return raw;
  const record = raw as Record<string, unknown>;
  const numeric =
    typeof record.value === 'number'
      ? record.value
      : typeof record.value === 'string' && record.value.trim()
        ? Number(record.value)
        : Number.NaN;
  if (!Number.isFinite(numeric)) return raw;
  const rawValue =
    typeof record.rawValue === 'number' && Number.isFinite(record.rawValue)
      ? record.rawValue
      : numeric;
  const value = rawValue * calibration.factor;
  if (!Number.isFinite(value)) return raw;
  return {
    ...record,
    value,
    rawValue,
    calibrationFactor: calibration.factor,
    calibrationVersion: calibration.version,
  };
}

export function applyCurrentCalibrationToEquipmentSample(
  sample: TelemetrySample,
  equipment: EquipmentNode | undefined,
): TelemetrySample {
  const calibration = activeCurrentCalibration(equipment);
  if (!calibration || sample.reported.currentA === undefined) return sample;
  return {
    ...sample,
    reported: {
      ...sample.reported,
      currentA: calibratedReportedCurrent(sample.reported.currentA, calibration),
    },
  };
}
