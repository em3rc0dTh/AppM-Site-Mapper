import type { TelemetrySample } from '@/modules/telemetry/domain/entities';

export interface TelemetryHistoryWriter {
  write(sample: TelemetrySample): Promise<void>;
  writeDurable?(sample: TelemetrySample): Promise<void>;
  /**
   * P1/P2 BFDB canonical projection. The store derives power/lifetime,
   * persists canonical history + Current State transactionally and returns
   * the canonical sample that may be published to LIVE/Modbus.
   */
  projectCanonicalSample?(
    sample: TelemetrySample,
    maxIntegrationGapSeconds: number,
  ): Promise<TelemetrySample>;
  /** Atomic, durable, cross-replica SNMP poll barrier. Must not fall back to per-feed writes. */
  commitSnmpBatch?(
    sourceIdentity: string,
    observedAt: string,
    samples: readonly TelemetrySample[],
  ): Promise<'committed' | 'already_committed'>;
  /** Optional durability-backed anti-replay read; supported by HttpTelemetryStore. */
  queryLatestEntities?(
    targetIds: readonly string[],
    targetType: TelemetrySample['targetType'],
  ): Promise<readonly TelemetrySample[]>;
}

export interface TelemetryHistoryWriterDiagnostics {
  readonly enabled: boolean;
  readonly writes: number;
  readonly rowsAccepted: number;
  readonly failures: number;
  readonly lastWriteAt: string | null;
  readonly lastError: string | null;
}
