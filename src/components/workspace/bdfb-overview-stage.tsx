import type { ReactNode } from 'react';

import { Front01StageTabs } from '@/components/workspace/front-01-stage-tabs';

type Props = Readonly<{
  isGeneralView: boolean;
  canReadTelemetry: boolean;
  compactHeading: boolean;
  label: string;
  physicalHeading: string;
  operationHeading: string;
  headingStatus: ReactNode;
  physical: ReactNode;
  operation: ReactNode;
}>;

/** Only the general BDFB stage exposes the existing read-only operational canvas. */
export function BdfbOverviewStage({
  isGeneralView,
  canReadTelemetry,
  compactHeading,
  label,
  physicalHeading,
  operationHeading,
  headingStatus,
  physical,
  operation,
}: Props) {
  if (!isGeneralView || !canReadTelemetry) {
    return (
      <section className="front01-stage">
        <div className="front01-stage-heading-row">
          <h1 className="front01-stage-heading">{physicalHeading}</h1>
          {headingStatus}
        </div>
        {physical}
      </section>
    );
  }

  return (
    <Front01StageTabs
      compactHeading={compactHeading}
      label={label}
      physicalHeading={physicalHeading}
      operationHeading={operationHeading}
      headingStatus={headingStatus}
      physical={physical}
      operation={operation}
    />
  );
}
