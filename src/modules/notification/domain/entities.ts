import type {
  AlarmOccurrence,
  AlarmSeverity,
  AlarmTransition,
} from '@/modules/alarm/domain/entities';

export type NotificationEventType = 'alarm.raised' | 'alarm.acknowledged' | 'alarm.cleared';

export type NotificationConnectorType = 'WEBHOOK' | 'RELAY' | 'SYSLOG' | 'SMTP' | 'SNMP_V2C';

export type NotificationDeliveryState =
  'PENDING' | 'DISPATCHING' | 'RETRYING' | 'DELIVERED' | 'FAILED';

export interface AlarmNotificationEvent {
  readonly id: string;
  readonly alarmId: string;
  readonly eventType: NotificationEventType;
  readonly severity: AlarmSeverity;
  readonly alarmCode: string;
  readonly message: string;
  readonly source: {
    readonly id: string;
    readonly name: string;
    readonly type: string;
    readonly site?: string;
    readonly location?: string;
  };
  readonly measurement?: {
    readonly metric?: string;
    readonly value: number;
    readonly unit?: string;
    readonly threshold?: number;
  };
  readonly occurredAt: string;
  readonly actorId?: string;
}

export interface NotificationDelivery {
  readonly id: string;
  readonly eventId: string;
  readonly connectorId: string;
  readonly connectorType: NotificationConnectorType;
  readonly event: AlarmNotificationEvent;
  readonly state: NotificationDeliveryState;
  readonly attempt: number;
  readonly nextAttemptAt: string;
  readonly leaseUntil?: string;
  readonly deliveredAt?: string;
  readonly lastError?: {
    readonly code: string;
    readonly message: string;
  };
  readonly createdAt: string;
  readonly updatedAt: string;
}

function eventTypeForTransition(transition: AlarmTransition): NotificationEventType | null {
  if (transition.toState === 'ACTIVE') return 'alarm.raised';
  if (transition.toState === 'ACKNOWLEDGED') return 'alarm.acknowledged';
  if (transition.toState === 'RESOLVED') return 'alarm.cleared';
  return null;
}

export function alarmNotificationEventFromTransition(
  occurrence: AlarmOccurrence,
  transition: AlarmTransition,
): AlarmNotificationEvent | null {
  const eventType = eventTypeForTransition(transition);
  if (!eventType) return null;

  const path = occurrence.targetPathSnapshot ?? [];
  const target = path.at(-1);
  const site = path.find((item) => item.kind === 'SITE')?.name;
  const location =
    path
      .map((item) => item.name)
      .filter(Boolean)
      .join(' > ') || undefined;
  const numericEvidence = [...occurrence.evidenceRefs]
    .reverse()
    .find((item) => typeof item.value === 'number' && Number.isFinite(item.value));

  return {
    id: occurrence.id + ':' + transition.id,
    alarmId: occurrence.id,
    eventType,
    severity: occurrence.severity,
    alarmCode: occurrence.alarmCode,
    message: occurrence.name,
    source: {
      id: occurrence.targetId,
      name: target?.name ?? occurrence.targetId,
      type: occurrence.targetType,
      ...(site ? { site } : {}),
      ...(location ? { location } : {}),
    },
    ...(numericEvidence
      ? {
          measurement: {
            ...(numericEvidence.metric ? { metric: numericEvidence.metric } : {}),
            value: numericEvidence.value as number,
            ...(numericEvidence.unit ? { unit: numericEvidence.unit } : {}),
            ...(typeof numericEvidence.assertThreshold === 'number'
              ? { threshold: numericEvidence.assertThreshold }
              : {}),
          },
        }
      : {}),
    occurredAt: transition.occurredAt,
    ...(transition.actorId ? { actorId: transition.actorId } : {}),
  };
}
