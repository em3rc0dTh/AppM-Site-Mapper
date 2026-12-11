import { createHmac } from 'node:crypto';

import type {
  NotificationConnector,
  NotificationDeliveryResult,
} from '@/modules/notification/application/notification-connector';
import type { NotificationDelivery } from '@/modules/notification/domain/entities';
import {
  connectorSecret,
  type WebhookConnectorConfig,
} from '@/modules/notification/infrastructure/notification-config';

export class WebhookNotificationConnector implements NotificationConnector {
  readonly id: string;
  readonly type: 'WEBHOOK' | 'RELAY';

  constructor(private readonly config: WebhookConnectorConfig) {
    this.id = config.id;
    this.type = config.type;
  }

  async send(delivery: NotificationDelivery): Promise<NotificationDeliveryResult> {
    const body = JSON.stringify(delivery.event);
    const headers: Record<string, string> = {
      'content-type': 'application/json',
      'x-sitemapper-event-id': delivery.eventId,
      'x-sitemapper-delivery-id': delivery.id,
    };

    if (this.config.bearerTokenEnv) {
      const token = connectorSecret(this.config.bearerTokenEnv);
      if (!token) {
        return {
          status: 'permanent_failure',
          error: {
            code: 'WEBHOOK_SECRET_MISSING',
            message: 'Configured bearer secret is missing.',
          },
        };
      }
      headers.authorization = 'Bearer ' + token;
    }

    if (this.config.hmacSecretEnv) {
      const secret = connectorSecret(this.config.hmacSecretEnv);
      if (!secret) {
        return {
          status: 'permanent_failure',
          error: { code: 'WEBHOOK_SECRET_MISSING', message: 'Configured HMAC secret is missing.' },
        };
      }
      headers['x-sitemapper-signature'] =
        'sha256=' + createHmac('sha256', secret).update(body).digest('hex');
    }

    try {
      const response = await fetch(this.config.url, {
        method: 'POST',
        headers,
        body,
        cache: 'no-store',
        signal: AbortSignal.timeout(this.config.timeoutMs ?? 5_000),
      });
      if (response.ok) {
        const providerMessageId =
          response.headers.get('x-request-id') ?? response.headers.get('x-correlation-id');
        return {
          status: 'delivered',
          ...(providerMessageId ? { providerMessageId } : {}),
        };
      }
      if ([408, 425, 429].includes(response.status) || response.status >= 500) {
        return {
          status: 'temporary_failure',
          error: {
            code: 'WEBHOOK_HTTP_' + response.status,
            message: 'Webhook returned retryable HTTP status ' + response.status + '.',
          },
        };
      }
      return {
        status: 'permanent_failure',
        error: {
          code: 'WEBHOOK_HTTP_' + response.status,
          message: 'Webhook rejected delivery with HTTP status ' + response.status + '.',
        },
      };
    } catch (error) {
      return {
        status: 'temporary_failure',
        error: {
          code: 'WEBHOOK_UNAVAILABLE',
          message: error instanceof Error ? error.message.slice(0, 240) : 'Webhook unavailable.',
        },
      };
    }
  }
}
