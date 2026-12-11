export async function register() {
  if (process.env.NEXT_RUNTIME === 'nodejs' && process.env.NOTIFICATIONS_ENABLED === 'true') {
    const { getNotificationRuntime } =
      await import('./modules/notification/infrastructure/notification-runtime');
    await getNotificationRuntime().catch((error) => {
      console.error(
        JSON.stringify({
          level: 'error',
          message: 'notification.runtime.initialization_failed',
          context: { reason: error instanceof Error ? error.message : 'unknown' },
          timestamp: new Date().toISOString(),
        }),
      );
    });
  }
  if (process.env.NEXT_RUNTIME === 'nodejs' && process.env.SITE_MAPPER_SEED_PROFILE?.trim()) {
    const { getMongoDatabase } = await import('./shared/infrastructure/mongodb/client');
    await getMongoDatabase();
  }
  if (process.env.NEXT_RUNTIME === 'nodejs' && process.env.TELEMETRY_ENABLED === 'true') {
    const { getTelemetryRuntime } =
      await import('./modules/telemetry/infrastructure/telemetry-runtime');
    await getTelemetryRuntime();
  }
  if (
    process.env.NEXT_RUNTIME === 'nodejs' &&
    process.env.INDUSTRIAL_TIMESCALE_ENABLED === 'true'
  ) {
    const { startIndustrialHistoryDelivery } =
      await import('./modules/telemetry/infrastructure/industrial/timescale-outbox');
    startIndustrialHistoryDelivery();
  }
}
