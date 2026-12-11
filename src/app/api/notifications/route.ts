import { NextResponse } from 'next/server';

import { requirePermission } from '@/modules/identity/application/current-session';
import { getNotificationRuntime } from '@/modules/notification/infrastructure/notification-runtime';

export const runtime = 'nodejs';
export const dynamic = 'force-dynamic';

export async function GET() {
  const auth = await requirePermission('alarms:read');
  if (!auth.ok) return NextResponse.json({ error: auth.error }, { status: 401 });

  try {
    return NextResponse.json(await (await getNotificationRuntime()).diagnostics(), {
      headers: { 'Cache-Control': 'no-store' },
    });
  } catch (error) {
    return NextResponse.json(
      {
        enabled: process.env.NOTIFICATIONS_ENABLED === 'true',
        error: error instanceof Error ? error.message : 'NOTIFICATION_RUNTIME_UNAVAILABLE',
      },
      { status: 503, headers: { 'Cache-Control': 'no-store' } },
    );
  }
}
