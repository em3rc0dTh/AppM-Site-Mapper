import type {
  NotificationConnectorType,
  NotificationDelivery,
} from '@/modules/notification/domain/entities';

export interface NotificationDeliveryResult {
  readonly status: 'delivered' | 'temporary_failure' | 'permanent_failure';
  readonly providerMessageId?: string;
  readonly error?: {
    readonly code: string;
    readonly message: string;
  };
}

export interface NotificationConnector {
  readonly id: string;
  readonly type: NotificationConnectorType;
  send(delivery: NotificationDelivery): Promise<NotificationDeliveryResult>;
}
