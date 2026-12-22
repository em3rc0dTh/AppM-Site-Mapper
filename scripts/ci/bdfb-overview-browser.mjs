import assert from 'node:assert/strict';
import { mkdir, writeFile } from 'node:fs/promises';
import { createRequire } from 'node:module';
import { join } from 'node:path';

assert.equal(process.env.GITHUB_ACTIONS, 'true', 'Disposable GitHub runner only');
const base = 'http://127.0.0.1:3000';
const require = createRequire('/tmp/bdfb-browser/package.json');
const { chromium } = require('playwright');
const cases = JSON.parse(process.env.BDFB_CASES || '[]');
assert.equal(cases.length, 3);
const artifacts = 'artifacts/bdfb-overview-browser';
await mkdir(artifacts, { recursive: true });
const browser = await chromium.launch({ headless: true });
const page = await browser.newPage({ viewport: { width: 1920, height: 1080 } });
const report = [];
const record = (qdf, check, status, detail = '') => {
  report.push({ qdf, check, status, detail });
  console.log(`[${status}] ${qdf} ${check} ${detail}`);
};

async function getNode(id) {
  const response = await page.request.get(base + '/api/topology/' + encodeURIComponent(id));
  assert.equal(response.status(), 200);
  return response.json();
}

async function shot(qdf, stage) {
  await page.screenshot({ path: join(artifacts, `${qdf}-${stage}.png`), fullPage: true });
}

async function switchTab(name) {
  const tab = page.locator('#sm-bdfb-tab-' + name);
  await tab.click();
  assert.equal(await tab.getAttribute('aria-selected'), 'true');
  await page.locator('#sm-bdfb-panel-' + name).waitFor({ state: 'visible' });
}

async function responseFor(path, deviceId, action) {
  const responsePromise = page.waitForResponse(
    (r) => {
      const url = new URL(r.url());
      return (
        url.origin === base &&
        url.pathname === path &&
        url.searchParams.get('deviceId') === deviceId
      );
    },
    { timeout: 45000 },
  );
  await action();
  const response = await responsePromise;
  assert.equal(response.status(), 200, path);
  return response.json();
}

try {
  await page.goto(base + '/login');
  await page.locator('input[name="email"]').fill(process.env.BDFB_BROWSER_EMAIL);
  await page.locator('input[name="password"]').fill(process.env.BDFB_BROWSER_PASSWORD);
  await page.locator('button[type="submit"]').click();
  await page.waitForURL((url) => !url.pathname.includes('/login'), { timeout: 45000 });
  record('LAB', 'Chromium authentication', 'PASS');

  for (const { qdf, deviceId, panelId, breakerId, chassisId } of cases) {
    const device = await getNode(deviceId);
    assert.equal(device.node.name, 'BDFB ' + qdf);
    await page.goto(base + device.deepLink);
    const physical = page.locator('#front01-tab-physical');
    const operation = page.locator('#front01-tab-operation');
    await physical.waitFor({ state: 'visible' });
    assert.equal(await physical.getAttribute('aria-selected'), 'true');
    assert.equal(await page.locator('.front01-primary-tabs [role="tab"]').count(), 2);
    assert.equal(await page.locator('#front01-tab-maintenance').count(), 0);
    await page.locator('#front01-panel-physical .bdfb-chassis').waitFor({ state: 'visible' });
    record(qdf, 'general physical overview; two tabs; no maintenance', 'PASS');
    await shot(qdf, 'physical');

    const feeds = await responseFor('/api/telemetry/snmp/feeds', deviceId, () => operation.click());
    assert.equal(await operation.getAttribute('aria-selected'), 'true');
    assert.equal(await page.locator('.sm-bdfb-inspector-tabs [role="tab"]').count(), 5);
    assert.equal(await page.locator('#sm-bdfb-tab-settings').count(), 0);
    assert.equal(feeds.deviceId, deviceId);
    const live = feeds.feeds.filter(
      (f) => Number.isFinite(f.currentA) && Number.isFinite(f.voltageV),
    );
    assert.equal(live.length, 2, qdf + ' independent SNMP feeds');
    assert.ok(live.every((f) => f.sourceIdentity === 'INT-SNMP-' + qdf));
    await page.locator('.front01-snmp-summary').waitFor({ state: 'visible' });
    record(
      qdf,
      'operation overview and real SNMP poll through browser',
      'PASS',
      '2 scoped current/voltage feeds from controlled agent',
    );
    await shot(qdf, 'overview');

    const profile = await responseFor('/api/telemetry/snmp/controller-profile', deviceId, () =>
      switchTab('feeds'),
    );
    if (!profile.profile) {
      await page
        .locator('#sm-bdfb-panel-feeds [role="alert"]')
        .filter({ hasText: 'SNMP_PROFILE_UNAVAILABLE' })
        .waitFor();
      record(
        qdf,
        'SNMP input/MIB tab',
        'BLOCKED_LAB_PROFILE',
        'navigation works; controlled seed has no controller MIB profile',
      );
    } else {
      await page.locator('#sm-bdfb-panel-feeds .front01-snmp-table').waitFor();
      record(qdf, 'SNMP input/MIB table', 'PASS');
    }
    await shot(qdf, 'feeds');

    const historyProfile = await responseFor(
      '/api/telemetry/snmp/controller-profile',
      deviceId,
      () => switchTab('history'),
    );
    if (!historyProfile.profile?.balance?.normalization) {
      await page
        .locator('#sm-bdfb-panel-history [role="alert"]')
        .filter({ hasText: 'SNMP_QDF_NORMALIZATION_UNAVAILABLE' })
        .waitFor();
      record(
        qdf,
        'controller history',
        'BLOCKED_LAB_PROFILE',
        'normalization not commissioned in controlled seed; no synthetic chart asserted',
      );
    } else {
      await page.locator('#sm-bdfb-panel-history .sm-snmp-history-metrics svg').first().waitFor();
      record(qdf, 'controller history chart', 'PASS');
    }
    await shot(qdf, 'history');

    await switchTab('alarms');
    await page.locator('#sm-bdfb-panel-alarms .front01-alarm-table').waitFor();
    record(qdf, 'alarm view', 'PASS');
    await shot(qdf, 'alarms');

    const traps = await responseFor('/api/telemetry/industrial/traps', deviceId, () =>
      switchTab('traps'),
    );
    const rows = page.locator('#sm-bdfb-panel-traps tbody tr');
    if (qdf === 'QDF-2') {
      assert.equal(traps.sourceConfigured, true);
      assert.ok(traps.events.length > 0, 'Controlled trap event must reach browser');
      assert.ok(traps.events.every((e) => e.sourceIdentity === 'INT-TRAP-QDF-2'));
      await rows.first().waitFor({ state: 'visible' });
      await rows.first().click();
      assert.equal(await rows.first().getAttribute('data-selected'), 'true');
      record(
        qdf,
        'SNMP Trap receiver to browser table and detail',
        'PASS',
        `${traps.events.length} scoped events`,
      );
    } else {
      assert.equal(traps.sourceConfigured, false);
      assert.equal(traps.events.length, 0);
      assert.equal(await rows.count(), 0);
      record(
        qdf,
        'Trap source isolation',
        'PASS',
        'No QDF-2 trap leaked; this lab does not send traps for this QDF',
      );
    }
    await shot(qdf, 'traps');

    await physical.click();
    await page.locator('#front01-panel-physical .bdfb-chassis').waitFor({ state: 'visible' });
    assert.equal(await page.locator('#front01-panel-operation').count(), 0);
    for (const [key, id] of [
      ['panel', panelId],
      ['breaker', breakerId],
    ]) {
      await page.goto(base + device.deepLink + '?' + new URLSearchParams({ [key]: id }));
      await page.locator('.bdfb-chassis').waitFor({ state: 'visible' });
      assert.equal(await page.locator('#front01-tab-operation').count(), 0);
      record(qdf, key + ' focused route remains physical-only', 'PASS');
    }
    for (const [kind, id] of [
      ['chassis', chassisId],
      ['panel', panelId],
      ['breaker', breakerId],
    ]) {
      await page.goto(base + '/device/' + encodeURIComponent(id));
      await page.locator('main').waitFor({ state: 'visible' });
      assert.ok(!new URL(page.url()).pathname.includes('/login'));
      assert.equal(await page.locator('#sm-bdfb-tab-traps').count(), 0);
      record(qdf, kind + ' equipment route does not expose BDFB traps', 'PASS');
    }
  }
} catch (error) {
  record('LAB', 'browser execution', 'FAIL', String(error));
  await page.screenshot({ path: join(artifacts, 'failure.png'), fullPage: true }).catch(() => {});
  throw error;
} finally {
  await writeFile(join(artifacts, 'results.json'), JSON.stringify(report, null, 2) + '\n');
  await browser.close();
}
