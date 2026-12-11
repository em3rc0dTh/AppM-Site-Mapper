import { createSocket } from 'node:dgram';
import { hostname } from 'node:os';
import { createConnection, type Socket } from 'node:net';
import { connect as connectTls } from 'node:tls';

import type {
  NotificationConnector,
  NotificationDeliveryResult,
} from '@/modules/notification/application/notification-connector';
import type { NotificationDelivery } from '@/modules/notification/domain/entities';
import type { SyslogConnectorConfig } from '@/modules/notification/infrastructure/notification-config';

function safeToken(value: string): string {
  return value.replace(/[^A-Za-z0-9_.-]/g, '_').slice(0, 64) || '-';
}

function severityCode(severity: NotificationDelivery['event']['severity']): number {
  if (severity === 'CRITICAL') return 2;
  if (severity === 'WARNING') return 4;
  return 6;
}

function payloadFor(delivery: NotificationDelivery, facility: number): string {
  const event = delivery.event;
  const priority = facility * 8 + severityCode(event.severity);
  const body = JSON.stringify({
    eventId: event.id,
    alarmId: event.alarmId,
    eventType: event.eventType,
    severity: event.severity,
    alarmCode: event.alarmCode,
    source: event.source,
    ...(event.measurement ? { measurement: event.measurement } : {}),
    occurredAt: event.occurredAt,
  });
  return (
    '<' +
    priority +
    '>1 ' +
    event.occurredAt +
    ' ' +
    safeToken(hostname()) +
    ' sitemapper - ' +
    safeToken(event.alarmCode) +
    ' - ' +
    body
  );
}

function sendUdp(host: string, port: number, payload: string): Promise<void> {
  return new Promise((resolve, reject) => {
    const socket = createSocket('udp4');
    const timer = setTimeout(() => {
      socket.close();
      reject(new Error('SYSLOG_TIMEOUT'));
    }, 3_000);
    socket.send(Buffer.from(payload), port, host, (error) => {
      clearTimeout(timer);
      socket.close();
      if (error) reject(error);
      else resolve();
    });
  });
}

function sendStream(config: SyslogConnectorConfig, payload: string): Promise<void> {
  return new Promise((resolve, reject) => {
    const port = config.port ?? (config.transport === 'tls' ? 6514 : 514);
    let socket: Socket | undefined;
    let settled = false;
    const finish = (error?: Error) => {
      if (settled) return;
      settled = true;
      socket?.destroy();
      if (error) reject(error);
      else resolve();
    };
    const timer = setTimeout(() => finish(new Error('SYSLOG_TIMEOUT')), 5_000);

    if (config.transport === 'tls') {
      const tlsSocket = connectTls({
        host: config.host,
        port,
        servername: config.serverName ?? config.host,
        rejectUnauthorized: true,
      });
      socket = tlsSocket;
      tlsSocket.once('secureConnect', () => {
        tlsSocket.end(payload + '\n', () => {
          clearTimeout(timer);
          finish();
        });
      });
      tlsSocket.once('error', (error) => {
        clearTimeout(timer);
        finish(error);
      });
      return;
    }

    const tcpSocket = createConnection({ host: config.host, port });
    socket = tcpSocket;
    tcpSocket.once('connect', () => {
      tcpSocket.end(payload + '\n', () => {
        clearTimeout(timer);
        finish();
      });
    });
    tcpSocket.once('error', (error) => {
      clearTimeout(timer);
      finish(error);
    });
  });
}

export class SyslogNotificationConnector implements NotificationConnector {
  readonly id: string;
  readonly type = 'SYSLOG' as const;

  constructor(private readonly config: SyslogConnectorConfig) {
    this.id = config.id;
  }

  async send(delivery: NotificationDelivery): Promise<NotificationDeliveryResult> {
    try {
      const payload = payloadFor(delivery, this.config.facility ?? 16);
      if ((this.config.transport ?? 'udp') === 'udp') {
        await sendUdp(this.config.host, this.config.port ?? 514, payload);
      } else {
        await sendStream(this.config, payload);
      }
      return { status: 'delivered' };
    } catch (error) {
      return {
        status: 'temporary_failure',
        error: {
          code: 'SYSLOG_UNAVAILABLE',
          message: error instanceof Error ? error.message.slice(0, 240) : 'Syslog unavailable.',
        },
      };
    }
  }
}
