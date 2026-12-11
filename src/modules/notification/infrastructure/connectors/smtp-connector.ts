import { createConnection, type Socket } from 'node:net';
import { connect as connectTls } from 'node:tls';

import type {
  NotificationConnector,
  NotificationDeliveryResult,
} from '@/modules/notification/application/notification-connector';
import type { NotificationDelivery } from '@/modules/notification/domain/entities';
import {
  connectorSecret,
  type SmtpConnectorConfig,
} from '@/modules/notification/infrastructure/notification-config';

interface SmtpResponse {
  readonly code: number;
  readonly lines: readonly string[];
}

class SmtpProtocolError extends Error {
  constructor(
    readonly code: number,
    message: string,
  ) {
    super(message);
  }
}

class SmtpResponseReader {
  private buffer = '';
  private current: string[] = [];
  private queued: SmtpResponse[] = [];
  private waiter:
    | {
        resolve: (value: SmtpResponse) => void;
        reject: (reason: Error) => void;
        timer: ReturnType<typeof setTimeout>;
      }
    | undefined;

  private readonly onData = (chunk: Buffer) => {
    this.buffer += chunk.toString('utf8');
    while (true) {
      const index = this.buffer.indexOf('\r\n');
      if (index < 0) break;
      const line = this.buffer.slice(0, index);
      this.buffer = this.buffer.slice(index + 2);
      this.current.push(line);
      if (/^\d{3} /.test(line)) {
        const response = { code: Number(line.slice(0, 3)), lines: [...this.current] };
        this.current = [];
        if (this.waiter) {
          const waiter = this.waiter;
          this.waiter = undefined;
          clearTimeout(waiter.timer);
          waiter.resolve(response);
        } else {
          this.queued.push(response);
        }
      }
    }
  };

  private readonly onError = (error: Error) => {
    if (!this.waiter) return;
    const waiter = this.waiter;
    this.waiter = undefined;
    clearTimeout(waiter.timer);
    waiter.reject(error);
  };

  constructor(private readonly socket: Socket) {
    socket.on('data', this.onData);
    socket.on('error', this.onError);
  }

  next(timeoutMs = 5_000): Promise<SmtpResponse> {
    const queued = this.queued.shift();
    if (queued) return Promise.resolve(queued);
    if (this.waiter) return Promise.reject(new Error('SMTP_RESPONSE_READER_BUSY'));
    return new Promise((resolve, reject) => {
      const timer = setTimeout(() => {
        this.waiter = undefined;
        reject(new Error('SMTP_RESPONSE_TIMEOUT'));
      }, timeoutMs);
      this.waiter = { resolve, reject, timer };
    });
  }

  dispose(): void {
    this.socket.off('data', this.onData);
    this.socket.off('error', this.onError);
    if (this.waiter) {
      const waiter = this.waiter;
      this.waiter = undefined;
      clearTimeout(waiter.timer);
      waiter.reject(new Error('SMTP_RESPONSE_READER_DISPOSED'));
    }
  }
}

function waitConnected(socket: Socket, event: 'connect' | 'secureConnect'): Promise<void> {
  return new Promise((resolve, reject) => {
    const timer = setTimeout(() => reject(new Error('SMTP_CONNECT_TIMEOUT')), 5_000);
    socket.once(event, () => {
      clearTimeout(timer);
      resolve();
    });
    socket.once('error', (error) => {
      clearTimeout(timer);
      reject(error);
    });
  });
}

async function command(
  socket: Socket,
  reader: SmtpResponseReader,
  text: string,
  expected: readonly number[],
): Promise<SmtpResponse> {
  const responsePromise = reader.next();
  socket.write(text + '\r\n');
  const response = await responsePromise;
  if (!expected.includes(response.code)) {
    throw new SmtpProtocolError(response.code, response.lines.join(' ').slice(0, 240));
  }
  return response;
}

function encodedSubject(value: string): string {
  const sanitized = value.replace(/[\r\n]/g, ' ').slice(0, 180);
  return '=?UTF-8?B?' + Buffer.from(sanitized, 'utf8').toString('base64') + '?=';
}

function bodyFor(delivery: NotificationDelivery): string {
  const event = delivery.event;
  return [
    'SiteMapper alarm notification',
    '',
    'Event: ' + event.eventType,
    'Severity: ' + event.severity,
    'Alarm: ' + event.alarmCode + ' — ' + event.message,
    'Source: ' + event.source.name,
    event.source.site ? 'Site: ' + event.source.site : '',
    event.source.location ? 'Location: ' + event.source.location : '',
    event.measurement
      ? 'Measurement: ' +
        String(event.measurement.value) +
        (event.measurement.unit ? ' ' + event.measurement.unit : '') +
        (typeof event.measurement.threshold === 'number'
          ? ' (threshold ' + event.measurement.threshold + ')'
          : '')
      : '',
    'Occurred: ' + event.occurredAt,
    event.actorId ? 'Actor: ' + event.actorId : '',
    'Alarm ID: ' + event.alarmId,
  ]
    .filter((line, index) => index < 2 || line)
    .join('\r\n');
}

function smtpMessage(config: SmtpConnectorConfig, delivery: NotificationDelivery): string {
  const event = delivery.event;
  const subject =
    (config.subjectPrefix ?? '[SiteMapper]') +
    ' [' +
    event.severity +
    '] ' +
    event.alarmCode +
    ' — ' +
    event.source.name;
  const headers = [
    'From: ' + config.from,
    'To: ' + config.to.join(', '),
    'Subject: ' + encodedSubject(subject),
    'Date: ' + new Date(event.occurredAt).toUTCString(),
    'Message-ID: <' + delivery.id.replace(/[^A-Za-z0-9._-]/g, '_') + '@sitemapper.local>',
    'MIME-Version: 1.0',
    'Content-Type: text/plain; charset=utf-8',
    'Content-Transfer-Encoding: 8bit',
  ];
  const body = bodyFor(delivery)
    .split('\r\n')
    .map((line) => (line.startsWith('.') ? '.' + line : line))
    .join('\r\n');
  return headers.join('\r\n') + '\r\n\r\n' + body;
}

async function runSession(
  config: SmtpConnectorConfig,
  delivery: NotificationDelivery,
): Promise<void> {
  const security = config.security ?? 'none';
  const port = config.port ?? (security === 'tls' ? 465 : 25);
  let socket: Socket;
  let reader: SmtpResponseReader;

  if (security === 'tls') {
    const tlsSocket = connectTls({
      host: config.host,
      port,
      servername: config.serverName ?? config.host,
      rejectUnauthorized: true,
    });
    socket = tlsSocket;
    reader = new SmtpResponseReader(socket);
    await waitConnected(socket, 'secureConnect');
  } else {
    socket = createConnection({ host: config.host, port });
    reader = new SmtpResponseReader(socket);
    await waitConnected(socket, 'connect');
  }

  try {
    const greeting = await reader.next();
    if (greeting.code !== 220) throw new SmtpProtocolError(greeting.code, greeting.lines.join(' '));
    await command(socket, reader, 'EHLO sitemapper.local', [250]);

    if (security === 'starttls') {
      await command(socket, reader, 'STARTTLS', [220]);
      reader.dispose();
      const tlsSocket = connectTls({
        socket,
        servername: config.serverName ?? config.host,
        rejectUnauthorized: true,
      });
      socket = tlsSocket;
      reader = new SmtpResponseReader(socket);
      await waitConnected(socket, 'secureConnect');
      await command(socket, reader, 'EHLO sitemapper.local', [250]);
    }

    if (config.usernameEnv && config.passwordEnv) {
      const username = connectorSecret(config.usernameEnv);
      const password = connectorSecret(config.passwordEnv);
      if (!username || !password) throw new SmtpProtocolError(535, 'SMTP credentials are missing.');
      const credential = Buffer.from('\0' + username + '\0' + password, 'utf8').toString('base64');
      await command(socket, reader, 'AUTH PLAIN ' + credential, [235]);
    }

    await command(socket, reader, 'MAIL FROM:<' + config.from + '>', [250]);
    for (const recipient of config.to) {
      await command(socket, reader, 'RCPT TO:<' + recipient + '>', [250, 251]);
    }
    await command(socket, reader, 'DATA', [354]);

    const responsePromise = reader.next(10_000);
    socket.write(smtpMessage(config, delivery) + '\r\n.\r\n');
    const accepted = await responsePromise;
    if (accepted.code !== 250) {
      throw new SmtpProtocolError(accepted.code, accepted.lines.join(' ').slice(0, 240));
    }

    try {
      await command(socket, reader, 'QUIT', [221]);
    } catch {
      // Message acceptance already completed.
    }
  } finally {
    reader.dispose();
    socket.destroy();
  }
}

export class SmtpNotificationConnector implements NotificationConnector {
  readonly id: string;
  readonly type = 'SMTP' as const;

  constructor(private readonly config: SmtpConnectorConfig) {
    this.id = config.id;
  }

  async send(delivery: NotificationDelivery): Promise<NotificationDeliveryResult> {
    try {
      await runSession(this.config, delivery);
      return { status: 'delivered' };
    } catch (error) {
      if (error instanceof SmtpProtocolError && error.code >= 500) {
        return {
          status: 'permanent_failure',
          error: { code: 'SMTP_' + error.code, message: error.message.slice(0, 240) },
        };
      }
      return {
        status: 'temporary_failure',
        error: {
          code: error instanceof SmtpProtocolError ? 'SMTP_' + error.code : 'SMTP_UNAVAILABLE',
          message: error instanceof Error ? error.message.slice(0, 240) : 'SMTP unavailable.',
        },
      };
    }
  }
}
