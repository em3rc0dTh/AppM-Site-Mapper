import type { DomainEntity } from '@/shared/domain/entity';

export type TelemetryTargetType = 'DEVICE' | 'EQUIPMENT' | 'ACCESS_PORT';

export interface TelemetryBinding extends DomainEntity {
  readonly revision?: number;
  /** Protocol names are integration data, not a closed runtime enum. */
  readonly protocol: string;
  readonly sourceIdentity: string;
  readonly sourcePointId?: string;
  /** Mandatory semantic discriminator. Source-level routing uses SOURCE. */
  readonly metric: string;
  readonly targetType: TelemetryTargetType;
  readonly targetId: string;
  readonly unit?: string;
  readonly attributes?: Readonly<Record<string, unknown>>;
}

export interface TelemetryMetricValue {
  readonly value: number;
  readonly observedAt: string;
  /** Measurement provenance. SOURCE is device-reported; DERIVED is computed by Site Mapper. */
  readonly origin?: 'SOURCE' | 'DERIVED';
  /** Stable formula identifier for auditable derived metrics. */
  readonly formula?: string;
  readonly quality?: 'GOOD' | 'ESTIMATED' | 'PARTIAL';
  /** Original source value before Site Mapper current calibration. */
  readonly rawValue?: number;
  readonly calibrationFactor?: number;
  readonly calibrationVersion?: string;
}

export interface BreakerTelemetryMetrics {
  readonly voltageV?: TelemetryMetricValue;
  readonly currentA?: TelemetryMetricValue;
  readonly powerW?: TelemetryMetricValue;
  readonly energyKwh?: TelemetryMetricValue;
}

export interface BreakerTelemetryState {
  readonly value: string;
  readonly observedAt: string;
}

export interface BreakerTelemetryReading {
  readonly deviceId: string;
  readonly sourceIdentity: string;
  readonly shelfId: string;
  readonly frameId: string;
  readonly panelId: string;
  readonly panelLabel: string;
  readonly breakerId: string;
  readonly breakerLabel: string;
  readonly rawPointId: string;
  /** Canonical 2x48 Modbus point identity used only by the Site Mapper output sidecar. */
  readonly modbusPointId?: string;
  readonly position: number;
  readonly metrics: BreakerTelemetryMetrics;
  readonly state?: BreakerTelemetryState;
  readonly receivedAt: string;
}

export interface TelemetrySample {
  readonly historyCapture?: 'PERSISTED' | 'FAILED' | 'DISABLED';
  /** Exact point and metric bindings for measurements relayed by a gateway. */
  readonly sourcePointId?: string;
  /** Frozen canonical Modbus point identity for restart-safe P2 rehydration. */
  readonly modbusPointId?: string;
  readonly metricBindingIds?: readonly string[];
  readonly bindingId: string;
  readonly targetId: string;
  readonly targetType: TelemetryTargetType;
  /** UI transport aliases retained while views migrate to targetId/targetType. */
  readonly entityId: string;
  readonly entityKind: TelemetryTargetType;
  readonly sourceIdentity: string;
  /** Original MQTT topic accepted by the normalizer. */
  readonly topic?: string;
  /** Human-readable topology target name captured at ingest time for operator diagnostics. */
  readonly targetName?: string;
  readonly reported: Readonly<Record<string, unknown>>;
  readonly receivedAt: string;
  readonly protocol?: 'GENERIC' | 'BFDB' | 'SNMP';
  readonly wireProfile?: 'FIELD_DUAL_12' | 'LEGACY_SINGLE_24';
  readonly wireProfileSource?: 'DECLARED' | 'DETECTED';
  readonly wireProfileMismatch?: boolean;
  readonly wireProfileDeclarationConflict?: boolean;
  readonly messageId?: string;
  readonly sourceObservedAt?: string;
  readonly sourceSentAt?: string;
  readonly breakerReadings?: readonly BreakerTelemetryReading[];
  readonly unmappedPointIds?: readonly string[];
}

export interface NormalizedTelemetryMessage {
  readonly sourceIdentity: string;
  readonly reported: Readonly<Record<string, unknown>>;
  readonly receivedAt: string;
  readonly topic: string;
  readonly protocol: 'GENERIC' | 'BFDB';
  readonly messageId?: string;
  readonly sourceObservedAt?: string;
  readonly sourceSentAt?: string;
}
