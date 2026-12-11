import type { NotificationConnector } from '@/modules/notification/application/notification-connector';
import { SnmpV2cNotificationConnector } from '@/modules/notification/infrastructure/connectors/snmp-v2c-connector';
import { SmtpNotificationConnector } from '@/modules/notification/infrastructure/connectors/smtp-connector';
import { SyslogNotificationConnector } from '@/modules/notification/infrastructure/connectors/syslog-connector';
import { WebhookNotificationConnector } from '@/modules/notification/infrastructure/connectors/webhook-connector';
import type { NotificationConnectorConfig } from '@/modules/notification/infrastructure/notification-config';

function connectorFromConfig(config: NotificationConnectorConfig): NotificationConnector {
  switch (config.type) {
    case 'WEBHOOK':
    case 'RELAY':
      return new WebhookNotificationConnector(config);
    case 'SYSLOG':
      return new SyslogNotificationConnector(config);
    case 'SMTP':
      return new SmtpNotificationConnector(config);
    case 'SNMP_V2C':
      return new SnmpV2cNotificationConnector(config);
  }
}

export function createConnectorRegistry(
  configs: readonly NotificationConnectorConfig[],
): ReadonlyMap<string, NotificationConnector> {
  const connectors = new Map<string, NotificationConnector>();
  for (const config of configs) {
    const connector = connectorFromConfig(config);
    connectors.set(connector.id, connector);
  }
  return connectors;
}
