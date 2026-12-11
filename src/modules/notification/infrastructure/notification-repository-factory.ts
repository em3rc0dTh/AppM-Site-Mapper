import type { NotificationRepository } from '@/modules/notification/application/notification-repository';
import { MemoryNotificationRepository } from '@/modules/notification/infrastructure/memory-notification-repository';
import { MongoNotificationRepository } from '@/modules/notification/infrastructure/mongo-notification-repository';
import { getPersistenceMode } from '@/modules/topology/infrastructure/topology-repository-factory';
import { getMongoDatabase } from '@/shared/infrastructure/mongodb/client';
import { getProcessSingleton } from '@/shared/infrastructure/process-singleton';

export async function createNotificationRepository(): Promise<NotificationRepository> {
  if (getPersistenceMode() === 'memory') {
    return getProcessSingleton<NotificationRepository>(
      'notification-memory-repository',
      () => new MemoryNotificationRepository(),
    );
  }
  return new MongoNotificationRepository(await getMongoDatabase());
}
