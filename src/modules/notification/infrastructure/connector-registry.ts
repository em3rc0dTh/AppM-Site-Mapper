import type { NotificationConnector } from '@/modules/notification/application/notification-connector';
import { SnmpV2cNotificationConnector } from '@/modules/notification/infrastructure/connectors/snmp-v2c-connector';
import { SmtpNotificationConnector } from '@/modules/notification/infrastructure/connectors/smtp-connector';
import { SyslogNotificationConnector } from '@/modules/notification/infrastructure/connectors/syslog-connector';
import { WebhookNotificationConnector } from '@/modules/notification/infrastructure/connectors/webhook-connector';
import type { NotificationConnectorConfig } from '@/modules/notification/infrastructure/notification-config';

export function createConnectorRegistry(
  configs: readonly NotificationConnectorConfig[],
): ReadonlyMap<string, NotificationConnector> {
  const connectors = new Map<string, NotificationConnector>();
  for (const config of configs) {
    const connector: NotificationConnector =
      config.type === 'WEBHOOK' || config.type === 'RELAY'
        ? new WebhookNotificationConnector(config)
        : config.type === 'SYSLOG'
          ? new SyslogNotificationConnector(config)
          : config.type === 'SMTP'
            ? new SmtpNotificationConnector(config)
            : new SnmpV2cNotificationConnector(config);
    connectors.set(connector.id, connector);
  }
  return connectors;
}
