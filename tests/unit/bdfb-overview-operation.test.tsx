import { readFileSync } from 'node:fs';
import { resolve } from 'node:path';
import { describe, expect, it } from 'vitest';

import { BdfbOverviewStage } from '../../src/components/workspace/bdfb-overview-stage';
import { renderWithIntl } from '../helpers/render-with-intl';

function renderStage(isGeneralView: boolean, canReadTelemetry: boolean) {
  return renderWithIntl(
    <BdfbOverviewStage
      isGeneralView={isGeneralView}
      canReadTelemetry={canReadTelemetry}
      compactHeading
      label="Views"
      physicalHeading="Physical view"
      operationHeading="BDFB"
      headingStatus={<span>Health</span>}
      physical={<div>Physical inventory</div>}
      operation={<div>Operational inspector</div>}
    />,
  );
}

describe('BDFB general overview operation recovery', () => {
  it('offers physical and operation only, defaulting to physical', () => {
    const markup = renderStage(true, true);
    expect(markup).toContain('id="front01-tab-physical"');
    expect(markup).toContain('id="front01-tab-operation"');
    expect(markup).toContain('aria-selected="true"');
    expect(markup).not.toContain('front01-tab-maintenance');
    expect(markup).toContain('Physical inventory');
    expect(markup).toContain('Health');
    expect(markup).not.toContain('Operational inspector');
  });

  it('keeps panel and breaker focus physical-only', () => {
    const markup = renderStage(false, true);
    expect(markup).toContain('Physical inventory');
    expect(markup).not.toContain('role="tablist"');
    expect(markup).not.toContain('Operational inspector');
  });

  it('does not expose operation without telemetry read permission', () => {
    const markup = renderStage(true, false);
    expect(markup).toContain('Physical inventory');
    expect(markup).not.toContain('role="tablist"');
    expect(markup).not.toContain('Operational inspector');
  });

  it('wires only BDFB overview to the existing operation inspector', () => {
    const page = readFileSync(
      resolve(process.cwd(), 'src/app/topology/[...path]/page.tsx'),
      'utf8',
    );
    const inspector = readFileSync(
      resolve(process.cwd(), 'src/components/power/bdfb-telemetry-inspector.tsx'),
      'utf8',
    );
    expect(page).toContain("node.kind === 'DEVICE' && bdfbPresentation ? (");
    expect(page).toContain('isGeneralView={!query.panel && !query.breaker}');
    expect(page).toContain("canReadTelemetry={hasPermission(auth.value.role, 'telemetry:read')}");
    expect(page).toContain('mode="operation"');
    expect(page).not.toContain('mode="maintenance"');
    expect(inspector).toContain("'overview', 'feeds', 'history', 'alarms', 'traps'");
  });
});
