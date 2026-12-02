import fs from 'node:fs';
import { describe, expect, it } from 'vitest';

const runtime = fs.readFileSync(
  new URL('../../src/modules/telemetry/infrastructure/telemetry-runtime.ts', import.meta.url),
  'utf8',
);

describe('MQTT PUBACK durable-capture boundary', () => {
  it('projects profiled MQTT from the durable canonical outbox, never directly after capture', () => {
    const delivery = runtime.indexOf('startCanonicalProjectionDelivery(async (envelope) => {');
    const replayProjection = runtime.indexOf(
      'return processTelemetryProjection(envelope.topic, payload, envelope.receivedAt);',
      delivery,
    );
    const capture = runtime.indexOf('await industrialOutbox!.enqueue(envelope);');
    const profiled = runtime.indexOf('const profiled = captureProfiles.some(', capture);
    const directGuard = runtime.indexOf('if (!profiled) {', profiled);
    const directProjection = runtime.indexOf(
      'void processTelemetryProjection(topic, payload, receivedAt)',
      directGuard,
    );

    expect(delivery).toBeGreaterThanOrEqual(0);
    expect(replayProjection).toBeGreaterThan(delivery);
    expect(capture).toBeGreaterThan(replayProjection);
    expect(profiled).toBeGreaterThan(capture);
    expect(directGuard).toBeGreaterThan(profiled);
    expect(directProjection).toBeGreaterThan(directGuard);

    const profiledSection = runtime.slice(capture, directGuard);
    expect(profiledSection).not.toContain('processTelemetryProjection(topic, payload, receivedAt)');
  });

  it('keeps the production guarantee explicit: fsynced spool before PUBACK', () => {
    expect(runtime).toContain('Profiled sources: fsynced spool before PUBACK.');
    expect(runtime).toContain('MQTT_DURABLE_CAPTURE_FAILED');
  });
});
