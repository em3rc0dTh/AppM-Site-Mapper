import { randomInt } from 'node:crypto';
import { createSocket } from 'node:dgram';

import type {
  NotificationConnector,
  NotificationDeliveryResult,
} from '@/modules/notification/application/notification-connector';
import type { NotificationDelivery } from '@/modules/notification/domain/entities';
import {
  connectorSecret,
  type SnmpV2cConnectorConfig,
} from '@/modules/notification/infrastructure/notification-config';

function lengthBytes(length: number): Buffer {
  if (length < 0x80) return Buffer.from([length]);
  const bytes: number[] = [];
  let current = length;
  while (current > 0) {
    bytes.unshift(current & 0xff);
    current >>>= 8;
  }
  return Buffer.from([0x80 | bytes.length, ...bytes]);
}

function tlv(tag: number, value: Buffer): Buffer {
  return Buffer.concat([Buffer.from([tag]), lengthBytes(value.length), value]);
}

function positiveIntegerPayload(value: number): Buffer {
  if (!Number.isSafeInteger(value) || value < 0) throw new Error('SNMP_INTEGER_INVALID');
  if (value === 0) return Buffer.from([0]);
  const bytes: number[] = [];
  let current = value;
  while (current > 0) {
    bytes.unshift(current & 0xff);
    current = Math.floor(current / 256);
  }
  if ((bytes[0]! & 0x80) !== 0) bytes.unshift(0);
  return Buffer.from(bytes);
}

function integer(value: number): Buffer {
  return tlv(0x02, positiveIntegerPayload(value));
}

function octets(value: string): Buffer {
  return tlv(0x04, Buffer.from(value, 'utf8'));
}

function base128(value: number): number[] {
  if (!Number.isSafeInteger(value) || value < 0) throw new Error('SNMP_OID_INVALID');
  const bytes = [value & 0x7f];
  let current = Math.floor(value / 128);
  while (current > 0) {
    bytes.unshift((current & 0x7f) | 0x80);
    current = Math.floor(current / 128);
  }
  return bytes;
}

function objectIdentifier(value: string): Buffer {
  const parts = value.split('.').map(Number);
  if (parts.length < 2 || parts.some((item) => !Number.isSafeInteger(item) || item < 0)) {
    throw new Error('SNMP_OID_INVALID');
  }
  if (parts[0]! > 2 || (parts[0]! < 2 && parts[1]! > 39)) throw new Error('SNMP_OID_INVALID');
  const encoded: number[] = [];
  encoded.push(...base128(parts[0]! * 40 + parts[1]!));
  for (const part of parts.slice(2)) encoded.push(...base128(part));
  return tlv(0x06, Buffer.from(encoded));
}

function timeTicks(value: number): Buffer {
  return tlv(0x43, positiveIntegerPayload(value));
}

function sequence(parts: readonly Buffer[], tag = 0x30): Buffer {
  return tlv(tag, Buffer.concat(parts));
}

function variable(oid: string, value: Buffer): Buffer {
  return sequence([objectIdentifier(oid), value]);
}

export function encodeSnmpV2TrapPacket(
  delivery: NotificationDelivery,
  community: string,
  notificationOid: string,
  baseOid: string,
): Buffer {
  const event = delivery.event;
  const vars = [
    variable('1.3.6.1.2.1.1.3.0', timeTicks(Math.max(0, Math.floor(process.uptime() * 100)))),
    variable('1.3.6.1.6.3.1.1.4.1.0', objectIdentifier(notificationOid)),
    variable(baseOid + '.1', octets(event.id)),
    variable(baseOid + '.2', octets(event.alarmId)),
    variable(baseOid + '.3', octets(event.eventType)),
    variable(baseOid + '.4', octets(event.severity)),
    variable(baseOid + '.5', octets(event.alarmCode)),
    variable(baseOid + '.6', octets(event.source.name)),
    variable(baseOid + '.7', octets(event.source.id)),
    variable(baseOid + '.8', octets(event.occurredAt)),
    variable(baseOid + '.9', octets(event.message)),
    ...(event.measurement
      ? [
          variable(
            baseOid + '.10',
            octets(
              String(event.measurement.value) +
                (event.measurement.unit ? ' ' + event.measurement.unit : ''),
            ),
          ),
        ]
      : []),
  ];
  const pdu = sequence(
    [integer(randomInt(1, 0x7fffffff)), integer(0), integer(0), sequence(vars)],
    0xa7,
  );
  return sequence([integer(1), octets(community), pdu]);
}

export class SnmpV2cNotificationConnector implements NotificationConnector {
  readonly id: string;
  readonly type = 'SNMP_V2C' as const;

  constructor(private readonly config: SnmpV2cConnectorConfig) {
    this.id = config.id;
  }

  async send(delivery: NotificationDelivery): Promise<NotificationDeliveryResult> {
    const community = connectorSecret(this.config.communityEnv);
    if (!community) {
      return {
        status: 'permanent_failure',
        error: {
          code: 'SNMP_COMMUNITY_MISSING',
          message: 'Configured SNMP community secret is missing.',
        },
      };
    }

    let packet: Buffer;
    try {
      packet = encodeSnmpV2TrapPacket(
        delivery,
        community,
        this.config.notificationOid,
        this.config.baseOid,
      );
    } catch (error) {
      return {
        status: 'permanent_failure',
        error: {
          code: 'SNMP_ENCODING_FAILED',
          message: error instanceof Error ? error.message : 'SNMP encoding failed.',
        },
      };
    }

    try {
      await new Promise<void>((resolve, reject) => {
        const socket = createSocket('udp4');
        const timer = setTimeout(() => {
          socket.close();
          reject(new Error('SNMP_SEND_TIMEOUT'));
        }, 3_000);
        socket.send(packet, this.config.port ?? 162, this.config.host, (error) => {
          clearTimeout(timer);
          socket.close();
          if (error) reject(error);
          else resolve();
        });
      });
      return { status: 'delivered' };
    } catch (error) {
      return {
        status: 'temporary_failure',
        error: {
          code: 'SNMP_UNAVAILABLE',
          message: error instanceof Error ? error.message.slice(0, 240) : 'SNMP unavailable.',
        },
      };
    }
  }
}
