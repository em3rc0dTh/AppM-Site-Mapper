import { isProductionDeployment } from '@/config/env';
import type { AlarmSeverity } from '@/modules/alarm/domain/entities';
import type {
  NotificationConnectorType,
  NotificationEventType,
} from '@/modules/notification/domain/entities';

interface BaseConnectorConfig {
  readonly id: string;
  readonly type: NotificationConnectorType;
  readonly enabled?: boolean;
  readonly events?: readonly NotificationEventType[];
}

export interface WebhookConnectorConfig extends BaseConnectorConfig {
  readonly type: 'WEBHOOK' | 'RELAY';
  readonly url: string;
  readonly timeoutMs?: number;
  readonly bearerTokenEnv?: string;
  readonly hmacSecretEnv?: string;
}

export interface SyslogConnectorConfig extends BaseConnectorConfig {
  readonly type: 'SYSLOG';
  readonly host: string;
  readonly port?: number;
  readonly transport?: 'udp' | 'tcp' | 'tls';
  readonly facility?: number;
  readonly serverName?: string;
}

export interface SmtpConnectorConfig extends BaseConnectorConfig {
  readonly type: 'SMTP';
  readonly host: string;
  readonly port?: number;
  readonly security?: 'none' | 'starttls' | 'tls';
  readonly serverName?: string;
  readonly from: string;
  readonly to: readonly string[];
  readonly usernameEnv?: string;
  readonly passwordEnv?: string;
  readonly subjectPrefix?: string;
}

export interface SnmpV2cConnectorConfig extends BaseConnectorConfig {
  readonly type: 'SNMP_V2C';
  readonly host: string;
  readonly port?: number;
  readonly communityEnv: string;
  readonly notificationOid: string;
  readonly baseOid: string;
}

export type NotificationConnectorConfig =
  WebhookConnectorConfig | SyslogConnectorConfig | SmtpConnectorConfig | SnmpV2cConnectorConfig;

export interface NotificationRuntimeConfig {
  readonly enabled: boolean;
  readonly connectors: readonly NotificationConnectorConfig[];
  readonly routes: Readonly<Record<AlarmSeverity, readonly string[]>>;
  readonly maxAttempts: number;
  readonly retryDelaysMs: readonly number[];
  readonly workerIntervalMs: number;
  readonly batchSize: number;
}

const ALL_EVENTS: readonly NotificationEventType[] = [
  'alarm.raised',
  'alarm.acknowledged',
  'alarm.cleared',
];

function parseJson(name: string, value: string | undefined, fallback: unknown): unknown {
  if (!value?.trim()) return fallback;
  try {
    return JSON.parse(value);
  } catch {
    throw new Error(name + ' must be valid JSON.');
  }
}

function positiveInt(value: unknown, fallback: number, max = 86_400_000): number {
  const parsed = typeof value === 'number' ? value : Number(value);
  return Number.isInteger(parsed) && parsed > 0 && parsed <= max ? parsed : fallback;
}

function parsePort(value: unknown, fallback: number): number {
  const parsed = Number(value ?? fallback);
  if (!Number.isInteger(parsed) || parsed < 1 || parsed > 65535) {
    throw new Error('Notification connector port must be between 1 and 65535.');
  }
  return parsed;
}

function parseId(value: unknown): string {
  if (typeof value !== 'string' || !/^[a-zA-Z0-9][a-zA-Z0-9._-]{0,63}$/.test(value)) {
    throw new Error('Notification connector id is invalid.');
  }
  return value;
}

function envName(value: unknown, field: string): string | undefined {
  if (value === undefined) return undefined;
  if (typeof value !== 'string' || !/^[A-Z][A-Z0-9_]{1,127}$/.test(value)) {
    throw new Error(field + ' must name an environment variable.');
  }
  return value;
}

function parseHost(value: unknown): string {
  if (typeof value !== 'string' || !value.trim() || /[\r\n]/.test(value)) {
    throw new Error('Notification connector host is invalid.');
  }
  return value.trim();
}

function parseOid(value: unknown, field: string): string {
  if (typeof value !== 'string' || !/^(?:0|1|2)(?:\.(?:0|[1-9]\d*)){2,}$/.test(value.trim())) {
    throw new Error(field + ' must be a numeric OID.');
  }
  return value.trim();
}

function parseEmail(value: unknown): string {
  if (
    typeof value !== 'string' ||
    /[\r\n]/.test(value) ||
    !/^[^@\s]+@[^@\s]+$/.test(value.trim())
  ) {
    throw new Error('SMTP address is invalid.');
  }
  return value.trim();
}

function parseEvents(value: unknown): readonly NotificationEventType[] | undefined {
  if (value === undefined) return undefined;
  if (!Array.isArray(value)) throw new Error('Connector events must be an array.');
  const allowed = new Set(ALL_EVENTS);
  return [
    ...new Set(
      value.map((item) => {
        if (typeof item !== 'string' || !allowed.has(item as NotificationEventType)) {
          throw new Error('Connector event type is invalid.');
        }
        return item as NotificationEventType;
      }),
    ),
  ];
}

function connectorConfig(raw: unknown): NotificationConnectorConfig {
  if (!raw || typeof raw !== 'object' || Array.isArray(raw)) {
    throw new Error('Notification connector must be an object.');
  }
  const item = raw as Record<string, unknown>;
  const parsedEvents = parseEvents(item.events);
  const common = {
    id: parseId(item.id),
    enabled: item.enabled !== false,
    ...(parsedEvents ? { events: parsedEvents } : {}),
  };
  const type = item.type;

  if (type === 'WEBHOOK' || type === 'RELAY') {
    if (typeof item.url !== 'string') throw new Error(type + ' connector requires url.');
    const url = new URL(item.url);
    if (!['http:', 'https:'].includes(url.protocol)) {
      throw new Error(type + ' connector only supports HTTP(S).');
    }
    if (type === 'RELAY' && url.protocol !== 'https:') {
      throw new Error('RELAY connector requires HTTPS.');
    }
    if (
      isProductionDeployment() &&
      type === 'WEBHOOK' &&
      url.protocol !== 'https:' &&
      process.env.NOTIFICATION_HTTP_PLAINTEXT_ACKNOWLEDGE !== 'true'
    ) {
      throw new Error(
        'Production HTTP webhook requires NOTIFICATION_HTTP_PLAINTEXT_ACKNOWLEDGE=true.',
      );
    }
    const bearerTokenEnv = envName(item.bearerTokenEnv, 'bearerTokenEnv');
    const hmacSecretEnv = envName(item.hmacSecretEnv, 'hmacSecretEnv');
    if (bearerTokenEnv && hmacSecretEnv) {
      throw new Error('Webhook connector accepts bearerTokenEnv or hmacSecretEnv, not both.');
    }
    if (type === 'RELAY' && !bearerTokenEnv && !hmacSecretEnv) {
      throw new Error('RELAY connector requires bearerTokenEnv or hmacSecretEnv.');
    }
    return {
      ...common,
      type,
      url: url.toString(),
      timeoutMs: positiveInt(item.timeoutMs, 5_000, 60_000),
      ...(bearerTokenEnv ? { bearerTokenEnv } : {}),
      ...(hmacSecretEnv ? { hmacSecretEnv } : {}),
    };
  }

  if (type === 'SYSLOG') {
    const transport =
      item.transport === 'tcp' || item.transport === 'tls' || item.transport === 'udp'
        ? item.transport
        : 'udp';
    if (
      isProductionDeployment() &&
      transport !== 'tls' &&
      process.env.NOTIFICATION_SYSLOG_PLAINTEXT_ACKNOWLEDGE !== 'true'
    ) {
      throw new Error(
        'Production plaintext Syslog requires NOTIFICATION_SYSLOG_PLAINTEXT_ACKNOWLEDGE=true.',
      );
    }
    const facility = Number(item.facility ?? 16);
    if (!Number.isInteger(facility) || facility < 0 || facility > 23) {
      throw new Error('Syslog facility must be between 0 and 23.');
    }
    return {
      ...common,
      type,
      host: parseHost(item.host),
      port: parsePort(item.port, transport === 'tls' ? 6514 : 514),
      transport,
      facility,
      ...(typeof item.serverName === 'string' && item.serverName.trim()
        ? { serverName: item.serverName.trim() }
        : {}),
    };
  }

  if (type === 'SMTP') {
    const security =
      item.security === 'tls' || item.security === 'starttls' || item.security === 'none'
        ? item.security
        : 'none';
    if (
      isProductionDeployment() &&
      security === 'none' &&
      process.env.NOTIFICATION_SMTP_PLAINTEXT_ACKNOWLEDGE !== 'true'
    ) {
      throw new Error(
        'Production plaintext SMTP requires NOTIFICATION_SMTP_PLAINTEXT_ACKNOWLEDGE=true.',
      );
    }
    const to = Array.isArray(item.to) ? item.to.map(parseEmail) : [];
    if (!to.length) throw new Error('SMTP connector requires at least one recipient.');
    const usernameEnv = envName(item.usernameEnv, 'usernameEnv');
    const passwordEnv = envName(item.passwordEnv, 'passwordEnv');
    if (Boolean(usernameEnv) !== Boolean(passwordEnv)) {
      throw new Error('SMTP usernameEnv and passwordEnv must be configured together.');
    }
    return {
      ...common,
      type,
      host: parseHost(item.host),
      port: parsePort(item.port, security === 'tls' ? 465 : 25),
      security,
      from: parseEmail(item.from),
      to,
      ...(usernameEnv ? { usernameEnv } : {}),
      ...(passwordEnv ? { passwordEnv } : {}),
      ...(typeof item.serverName === 'string' && item.serverName.trim()
        ? { serverName: item.serverName.trim() }
        : {}),
      ...(typeof item.subjectPrefix === 'string'
        ? { subjectPrefix: item.subjectPrefix.replace(/[\r\n]/g, ' ').slice(0, 80) }
        : {}),
    };
  }

  if (type === 'SNMP_V2C') {
    if (
      isProductionDeployment() &&
      process.env.NOTIFICATION_SNMP_V2C_ACKNOWLEDGE_PLAINTEXT !== 'true'
    ) {
      throw new Error(
        'Production SNMPv2c notification requires NOTIFICATION_SNMP_V2C_ACKNOWLEDGE_PLAINTEXT=true.',
      );
    }
    const communityEnv = envName(item.communityEnv, 'communityEnv');
    if (!communityEnv) throw new Error('SNMP_V2C connector requires communityEnv.');
    return {
      ...common,
      type,
      host: parseHost(item.host),
      port: parsePort(item.port, 162),
      communityEnv,
      notificationOid: parseOid(item.notificationOid, 'notificationOid'),
      baseOid: parseOid(item.baseOid, 'baseOid'),
    };
  }

  throw new Error('Unsupported notification connector type.');
}

function parseRoutes(
  raw: unknown,
  connectorIds: ReadonlySet<string>,
): Readonly<Record<AlarmSeverity, readonly string[]>> {
  if (!raw || typeof raw !== 'object' || Array.isArray(raw)) {
    throw new Error('NOTIFICATION_ROUTES_JSON must be an object.');
  }
  const record = raw as Record<string, unknown>;
  const parse = (severity: AlarmSeverity) => {
    const value = record[severity] ?? [];
    if (!Array.isArray(value)) throw new Error('Notification route must be an array.');
    return [
      ...new Set(
        value.map((candidate) => {
          if (typeof candidate !== 'string' || !connectorIds.has(candidate)) {
            throw new Error(
              'Notification route references unknown connector: ' + String(candidate),
            );
          }
          return candidate;
        }),
      ),
    ];
  };
  return {
    CRITICAL: parse('CRITICAL'),
    WARNING: parse('WARNING'),
    INFO: parse('INFO'),
  };
}

export function readNotificationConfig(): NotificationRuntimeConfig {
  const enabled = process.env.NOTIFICATIONS_ENABLED === 'true';
  if (!enabled) {
    return {
      enabled: false,
      connectors: [],
      routes: { CRITICAL: [], WARNING: [], INFO: [] },
      maxAttempts: 6,
      retryDelaysMs: [10_000, 30_000, 120_000, 300_000, 900_000],
      workerIntervalMs: 5_000,
      batchSize: 20,
    };
  }

  const connectorRaw = parseJson(
    'NOTIFICATION_CONNECTORS_JSON',
    process.env.NOTIFICATION_CONNECTORS_JSON,
    [],
  );
  if (!Array.isArray(connectorRaw)) {
    throw new Error('NOTIFICATION_CONNECTORS_JSON must be an array.');
  }
  const connectors = connectorRaw.map(connectorConfig).filter((item) => item.enabled !== false);
  const ids = new Set<string>();
  for (const connector of connectors) {
    if (ids.has(connector.id))
      throw new Error('Duplicate notification connector id: ' + connector.id);
    ids.add(connector.id);
  }

  const routeRaw = parseJson('NOTIFICATION_ROUTES_JSON', process.env.NOTIFICATION_ROUTES_JSON, {
    CRITICAL: [],
    WARNING: [],
    INFO: [],
  });
  const retryDelaysMs = (
    process.env.NOTIFICATION_RETRY_DELAYS_MS ?? '10000,30000,120000,300000,900000'
  )
    .split(',')
    .map((value) => positiveInt(value.trim(), 10_000))
    .filter((value, index, list) => list.indexOf(value) === index);

  return {
    enabled: true,
    connectors,
    routes: parseRoutes(routeRaw, ids),
    maxAttempts: positiveInt(process.env.NOTIFICATION_MAX_ATTEMPTS, 6, 100),
    retryDelaysMs: retryDelaysMs.length ? retryDelaysMs : [10_000],
    workerIntervalMs: positiveInt(process.env.NOTIFICATION_WORKER_INTERVAL_MS, 5_000, 60_000),
    batchSize: positiveInt(process.env.NOTIFICATION_BATCH_SIZE, 20, 500),
  };
}

export function connectorAcceptsEvent(
  config: NotificationConnectorConfig,
  eventType: NotificationEventType,
): boolean {
  return (config.events ?? ALL_EVENTS).includes(eventType);
}

export function connectorSecret(envVariableName: string | undefined): string | undefined {
  if (!envVariableName) return undefined;
  const value = process.env[envVariableName];
  return value?.trim() ? value : undefined;
}
