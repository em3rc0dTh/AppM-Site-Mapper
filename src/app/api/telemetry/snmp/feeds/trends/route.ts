import { requirePermission } from '@/modules/identity/application/current-session';
import { composeQdfHistoricalElectricalContract } from '@/modules/telemetry/application/qdf-electrical-contract';
import { composeQdfOperationalHistoricalContract } from '@/modules/telemetry/application/qdf-operational-contract';
import {
  projectOperationalHistoricalTotalCurrent,
  projectOperationalHistoricalTotalEnergy,
  projectOperationalHistoricalTotalPower,
  projectOperationalHistoricalVoltage,
} from '@/modules/telemetry/application/qdf-operational-projection';
import {
  assessBdfbInventory,
  bdfbHardwareProfile,
} from '@/modules/power/domain/bdfb-hardware-profile';
import { projectHistoricalQdfTotalCurrent } from '@/modules/telemetry/application/qdf-total-current';
import { projectHistoricalQdfTotalEnergy } from '@/modules/telemetry/application/qdf-total-energy';
import { projectHistoricalQdfTotalPower } from '@/modules/telemetry/application/qdf-total-power';
import {
  projectHistoricalQdfVoltage,
  qdfVoltageToleranceV,
} from '@/modules/telemetry/application/qdf-total-voltage';
import { isBdfbFeedPort } from '@/modules/telemetry/application/snmp-feed-service';
import {
  controllerProfileFromAttributes,
  type SnmpControllerProfile,
} from '@/modules/telemetry/domain/snmp-controller-profile';
import type { Signal } from '@/modules/telemetry/domain/industrial/observations';
import type { SnmpHistoricalBucket } from '@/modules/telemetry/infrastructure/http-telemetry-store';
import { getMongoDatabase } from '@/shared/infrastructure/mongodb/client';
import {
  TELEMETRY_HISTORY_WINDOWS,
  type TelemetryHistoryWindow,
} from '@/modules/telemetry/domain/history';
import { createTelemetryBindingRepository } from '@/modules/telemetry/infrastructure/telemetry-binding-repository-factory';
import { createTelemetryStoreClient } from '@/modules/telemetry/infrastructure/http-telemetry-store';
import { createTopologyRepository } from '@/modules/topology/infrastructure/topology-repository-factory';

export const runtime = 'nodejs';
export const dynamic = 'force-dynamic';

type FeedPort = Readonly<{
  id: string;
  name: string;
  attributes?: Readonly<Record<string, unknown>>;
}>;

type HistoricalSignalRow = Readonly<{
  signalId: string;
  eventId: string;
  observedAt: string;
  signal: Signal;
}>;

function rawNumber(signal: Signal): number | null {
  return typeof signal.rawValue === 'number' && Number.isFinite(signal.rawValue)
    ? signal.rawValue
    : null;
}

/**
 * Temporary operational recovery for the customer-facing 24h report.
 * Reuses the already-commissioned ELTEK balance contract:
 *   B = branch, A = total - branch.
 * It does not alter certified ACCESS_PORT bindings or LIVE telemetry.
 */
async function controllerBalance24hFeeds(
  profile: SnmpControllerProfile,
  ports: readonly FeedPort[],
): Promise<
  | readonly {
      accessPortId: string;
      label: string;
      side: 'A' | 'B';
      feedPosition: 'A' | 'B';
      sourceMode: 'FIELD';
      powerSourceMode: 'FIELD';
      voltageSourceMode: 'FIELD';
      verified: false;
      powerVerified: false;
      voltageVerified: false;
      points: readonly SnmpHistoricalBucket[];
      voltagePoints: readonly SnmpHistoricalBucket[];
    }[]
  | null
> {
  const balance = profile.balance;
  const normalization = balance?.normalization;
  if (!balance || !normalization) return null;

  const portA = ports.find((port) => port.attributes?.feed === 'A');
  const portB = ports.find((port) => port.attributes?.feed === 'B');
  if (!portA || !portB) return null;

  const db = await getMongoDatabase();
  const signalDocs = await db
    .collection<{ signalId: string; sourceIdentity: string; signal: Signal }>('industrial_signals')
    .find({
      sourceIdentity: profile.sourceIdentity,
      'signal.key': { $in: [balance.totalOid, balance.branchOid, balance.voltageOid] },
    })
    .toArray();

  const signalFor = (key: string) => {
    const matches = signalDocs.filter((row) => row.signal.key === key);
    return matches.length === 1 ? matches[0]! : null;
  };

  const totalSignal = signalFor(balance.totalOid);
  const branchSignal = signalFor(balance.branchOid);
  const voltageSignal = signalFor(balance.voltageOid);
  if (!totalSignal || !branchSignal || !voltageSignal) return null;

  const from = new Date(Date.now() - 24 * 60 * 60 * 1000).toISOString();
  const history = db.collection<HistoricalSignalRow>('industrial_signal_history');
  const readHistory = (signalId: string) =>
    history
      .find({ signalId, observedAt: { $gte: from } })
      .project<HistoricalSignalRow>({ _id: 0, signalId: 1, eventId: 1, observedAt: 1, signal: 1 })
      .sort({ observedAt: 1 })
      .toArray();
  const [totals, branches, voltages] = await Promise.all([
    readHistory(totalSignal.signalId),
    readHistory(branchSignal.signalId),
    readHistory(voltageSignal.signalId),
  ]);

  const totalByEvent = new Map(totals.map((row) => [row.eventId, row] as const));
  const branchByEvent = new Map(branches.map((row) => [row.eventId, row] as const));
  const voltageByEvent = new Map(voltages.map((row) => [row.eventId, row] as const));

  const bucketMs = 120_000;
  const coherentByBucket = new Map<
    string,
    {
      observedAt: string;
      currentA: number;
      currentB: number;
      voltageV: number;
    }
  >();

  for (const [eventId, totalRow] of totalByEvent) {
    const branchRow = branchByEvent.get(eventId);
    const voltageRow = voltageByEvent.get(eventId);
    if (!branchRow || !voltageRow) continue;

    const totalRaw = rawNumber(totalRow.signal);
    const branchRaw = rawNumber(branchRow.signal);
    const voltageRaw = rawNumber(voltageRow.signal);
    if (totalRaw === null || branchRaw === null || voltageRaw === null) continue;

    const totalA = totalRaw * normalization.totalCurrentScale;
    const currentB = branchRaw * normalization.branchCurrentScale;
    const currentA = totalA - currentB;
    const voltageV = voltageRaw * normalization.voltageScale;
    if (
      !Number.isFinite(currentA) ||
      !Number.isFinite(currentB) ||
      !Number.isFinite(voltageV) ||
      currentA < 0 ||
      currentB < 0
    )
      continue;

    const observedMs = Math.max(
      Date.parse(totalRow.signal.observedAt),
      Date.parse(branchRow.signal.observedAt),
      Date.parse(voltageRow.signal.observedAt),
    );
    if (!Number.isFinite(observedMs)) continue;
    const bucketAt = new Date(Math.floor(observedMs / bucketMs) * bucketMs).toISOString();
    coherentByBucket.set(bucketAt, {
      observedAt: new Date(observedMs).toISOString(),
      currentA,
      currentB,
      voltageV,
    });
  }

  const ordered = [...coherentByBucket.entries()].sort(([a], [b]) => a.localeCompare(b));
  if (ordered.length < 2) return null;

  const pointsFor = (side: 'A' | 'B'): readonly SnmpHistoricalBucket[] => {
    let previous: { observedAt: string; powerW: number } | null = null;
    return ordered.map(([bucketAt, value]) => {
      const currentA = side === 'A' ? value.currentA : value.currentB;
      const powerW = Math.abs(value.voltageV) * currentA;
      const previousAt = previous ? Date.parse(previous.observedAt) : NaN;
      const currentAt = Date.parse(value.observedAt);
      const coveredSeconds =
        previous && Number.isFinite(previousAt) && currentAt > previousAt
          ? (currentAt - previousAt) / 1000
          : 0;
      const acceptedCoverage = coveredSeconds > 0 && coveredSeconds <= 300 ? coveredSeconds : 0;
      const estimatedEnergyKwh =
        previous && acceptedCoverage > 0
          ? ((previous.powerW + powerW) / 2) * (acceptedCoverage / 3_600_000)
          : null;
      previous = { observedAt: value.observedAt, powerW };
      return {
        bucketAt,
        observedAt: value.observedAt,
        currentA,
        voltageV: value.voltageV,
        powerW,
        estimatedEnergyKwh,
        coveredSeconds: acceptedCoverage,
        sampleCount: 1,
        pairedSampleCount: 1,
      };
    });
  };

  const makeFeed = (port: FeedPort, side: 'A' | 'B') => {
    const points = pointsFor(side);
    return {
      accessPortId: port.id,
      label: port.name,
      side,
      feedPosition: side,
      sourceMode: 'FIELD' as const,
      powerSourceMode: 'FIELD' as const,
      voltageSourceMode: 'FIELD' as const,
      verified: false as const,
      powerVerified: false as const,
      voltageVerified: false as const,
      points,
      voltagePoints: points,
    };
  };

  return [makeFeed(portA, 'A'), makeFeed(portB, 'B')];
}

export async function GET(request: Request) {
  const auth = await requirePermission('telemetry:read');
  if (!auth.ok) return Response.json({ error: auth.error }, { status: 401 });
  const params = new URL(request.url).searchParams;
  const deviceId = params.get('deviceId');
  const window = params.get('window');
  if (
    !deviceId ||
    deviceId.length > 128 ||
    !window ||
    !TELEMETRY_HISTORY_WINDOWS.includes(window as TelemetryHistoryWindow)
  )
    return Response.json({ error: 'INVALID_REQUEST' }, { status: 400 });
  if (process.env.TELEMETRY_HISTORY_ENABLED !== 'true')
    return Response.json({ error: 'HISTORY_STORE_DISABLED' }, { status: 503 });

  const topology = await createTopologyRepository();
  const device = await topology.getById(deviceId);
  if (device?.kind !== 'DEVICE' || device.deviceType !== 'BDFB' || device.lifecycle !== 'ACTIVE')
    return Response.json({ error: 'BDFB_NOT_FOUND' }, { status: 404 });

  const equipment = (await topology.listEquipmentForDevice(deviceId)).filter(
    (item) => item.lifecycle === 'ACTIVE',
  );
  const ports = equipment.flatMap((item) => item.accessPorts.filter(isBdfbFeedPort)).slice(0, 4);
  const profile = bdfbHardwareProfile(device);
  const assessment = profile ? assessBdfbInventory(profile, equipment) : null;
  const voltageToleranceV = qdfVoltageToleranceV(device.attributes);
  const bindings = await createTelemetryBindingRepository();
  const history = createTelemetryStoreClient();
  try {
    const feeds = await Promise.all(
      ports.map(async (port) => {
        const active = (await bindings.listForTarget('ACCESS_PORT', port.id)).filter(
          (binding) => binding.lifecycle === 'ACTIVE' && binding.protocol === 'SNMP',
        );
        const currents = active.filter((item) => item.metric === 'CURRENT');
        const voltages = active.filter((item) => item.metric === 'VOLTAGE');
        // Never merge two different controllers or ambiguous OID assignments.
        const source = currents.length === 1 ? currents[0]!.sourceIdentity : null;
        const compatible =
          source &&
          voltages.length <= 1 &&
          (voltages.length === 0 || voltages[0]!.sourceIdentity === source);
        const points =
          source && compatible
            ? await history.querySnmpFeedSeries(port.id, source, window as TelemetryHistoryWindow)
            : [];
        const voltageSource = voltages.length === 1 ? voltages[0]!.sourceIdentity : null;
        const voltagePoints =
          voltageSource && voltageSource === source
            ? points
            : voltageSource
              ? await history.querySnmpFeedSeries(
                  port.id,
                  voltageSource,
                  window as TelemetryHistoryWindow,
                )
              : [];
        return {
          accessPortId: port.id,
          label: port.name,
          side:
            typeof port.attributes?.feed === 'string' && port.attributes.feed
              ? port.attributes.feed
              : null,
          feedPosition:
            typeof port.attributes?.feedPosition === 'string' && port.attributes.feedPosition
              ? port.attributes.feedPosition
              : null,
          sourceMode:
            currents[0]?.attributes?.commissioning === 'SYNTHETIC_LAB_ONLY'
              ? ('SYNTHETIC_LAB_ONLY' as const)
              : ('FIELD' as const),
          powerSourceMode:
            currents[0]?.attributes?.commissioning === 'SYNTHETIC_LAB_ONLY' ||
            voltages[0]?.attributes?.commissioning === 'SYNTHETIC_LAB_ONLY'
              ? ('SYNTHETIC_LAB_ONLY' as const)
              : ('FIELD' as const),
          voltageSourceMode:
            voltages[0]?.attributes?.commissioning === 'SYNTHETIC_LAB_ONLY'
              ? ('SYNTHETIC_LAB_ONLY' as const)
              : ('FIELD' as const),
          verified: port.attributes?.independentInputConfirmed === true,
          powerVerified:
            port.attributes?.independentInputConfirmed === true &&
            currents.length === 1 &&
            voltages.length === 1 &&
            Boolean(compatible),
          voltageVerified:
            port.attributes?.independentInputConfirmed === true && voltages.length === 1,
          points,
          voltagePoints,
        };
      }),
    );
    const totalCurrent = projectHistoricalQdfTotalCurrent(
      feeds.map((feed) => ({
        accessPortId: feed.accessPortId,
        position: feed.feedPosition ?? feed.side,
        verified: feed.verified,
        sourceMode: feed.sourceMode,
        points: feed.points,
      })),
      assessment?.expectedFeedCount ?? ports.length,
      assessment?.inventoryComplete ?? false,
    );
    const totalPower = projectHistoricalQdfTotalPower(
      feeds.map((feed) => ({
        accessPortId: feed.accessPortId,
        position: feed.feedPosition ?? feed.side,
        verified: feed.powerVerified,
        sourceMode: feed.powerSourceMode,
        points: feed.points,
      })),
      assessment?.expectedFeedCount ?? ports.length,
      assessment?.inventoryComplete ?? false,
    );
    const totalEnergy = projectHistoricalQdfTotalEnergy(
      feeds.map((feed) => ({
        accessPortId: feed.accessPortId,
        position: feed.feedPosition ?? feed.side,
        verified: feed.powerVerified,
        sourceMode: feed.powerSourceMode,
        points: feed.points,
      })),
      assessment?.expectedFeedCount ?? ports.length,
      assessment?.inventoryComplete ?? false,
    );
    const totalVoltage =
      voltageToleranceV !== null
        ? projectHistoricalQdfVoltage(
            feeds.map((feed) => ({
              accessPortId: feed.accessPortId,
              side: feed.side === 'A' || feed.side === 'B' ? feed.side : null,
              position: feed.feedPosition ?? feed.side,
              verified: feed.voltageVerified,
              sourceMode: feed.voltageSourceMode,
              points: feed.voltagePoints,
            })),
            assessment?.expectedFeedCount ?? ports.length,
            assessment?.inventoryComplete ?? false,
            voltageToleranceV,
          )
        : { busA: [], busB: [], total: [] };
    const qdfElectricalContract = composeQdfHistoricalElectricalContract(
      deviceId,
      window as TelemetryHistoryWindow,
      {
        current: totalCurrent,
        power: totalPower,
        voltage: totalVoltage,
        energy: totalEnergy,
        voltageToleranceV,
      },
    );
    const controllerProfile = controllerProfileFromAttributes(device.attributes);
    const controllerFeeds =
      window === '24h' && controllerProfile
        ? await controllerBalance24hFeeds(controllerProfile, ports)
        : null;
    const operationalFeeds = controllerFeeds ?? feeds;
    const operationalExpectedFeedCount = assessment?.expectedFeedCount ?? operationalFeeds.length;
    const operationalTotalCurrent = projectOperationalHistoricalTotalCurrent(
      operationalFeeds.map((feed) => ({
        accessPortId: feed.accessPortId,
        position: feed.feedPosition ?? feed.side,
        verified: feed.verified,
        sourceMode: feed.sourceMode,
        points: feed.points,
      })),
      operationalExpectedFeedCount,
    );
    const operationalTotalPower = projectOperationalHistoricalTotalPower(
      operationalFeeds.map((feed) => ({
        accessPortId: feed.accessPortId,
        position: feed.feedPosition ?? feed.side,
        verified: feed.powerVerified,
        sourceMode: feed.powerSourceMode,
        points: feed.points,
      })),
      operationalExpectedFeedCount,
    );
    const operationalTotalEnergy = projectOperationalHistoricalTotalEnergy(
      operationalFeeds.map((feed) => ({
        accessPortId: feed.accessPortId,
        position: feed.feedPosition ?? feed.side,
        verified: feed.powerVerified,
        sourceMode: feed.powerSourceMode,
        points: feed.points,
      })),
      operationalExpectedFeedCount,
    );
    const operationalTotalVoltage = projectOperationalHistoricalVoltage(
      operationalFeeds.map((feed) => ({
        accessPortId: feed.accessPortId,
        side: feed.side === 'A' || feed.side === 'B' ? feed.side : null,
        position: feed.feedPosition ?? feed.side,
        verified: feed.voltageVerified,
        sourceMode: feed.voltageSourceMode,
        points: feed.voltagePoints,
      })),
      operationalExpectedFeedCount,
    );
    const qdfOperationalContract = composeQdfOperationalHistoricalContract(
      deviceId,
      window as TelemetryHistoryWindow,
      {
        current: operationalTotalCurrent,
        power: operationalTotalPower,
        voltage: operationalTotalVoltage,
        energy: operationalTotalEnergy,
      },
    );
    return Response.json(
      {
        deviceId,
        window,
        feeds,
        totalCurrent: {
          unit: 'A',
          semantics: 'SUM_VERIFIED_INDEPENDENT_INPUTS',
          points: totalCurrent,
        },
        totalPower: {
          unit: 'kW',
          semantics: 'SUM_VERIFIED_PAIRED_VOLTAGE_CURRENT',
          points: totalPower,
        },
        totalEnergy: {
          unit: 'kWh',
          semantics: 'SUM_VERIFIED_FEED_ENERGY_OVER_OBSERVED_INTERVALS',
          source: 'DERIVED_FROM_PAIRED_VOLTAGE_CURRENT',
          maxIntegratedGapSeconds: 120,
          points: totalEnergy,
        },
        totalVoltage: {
          unit: 'V',
          semantics: 'COHERENT_REPRESENTATIVE_A_B_BUS_VOLTAGE',
          toleranceV: voltageToleranceV,
          ...totalVoltage,
        },
        energySource: 'ESTIMATED_FROM_PAIRED_VOLTAGE_CURRENT',
        maxIntegratedGapSeconds: 120,
        qdfElectricalContract,
        qdfOperationalContract,
        operationalTotalCurrent: {
          unit: 'A',
          semantics: 'SUM_OPERATIONAL_INPUTS',
          points: operationalTotalCurrent,
        },
        operationalTotalPower: {
          unit: 'kW',
          semantics: 'SUM_OPERATIONAL_PAIRED_VOLTAGE_CURRENT',
          points: operationalTotalPower,
        },
        operationalTotalEnergy: {
          unit: 'kWh',
          semantics: 'SUM_OPERATIONAL_FEED_ENERGY_OVER_OBSERVED_INTERVALS',
          source: 'DERIVED_FROM_PAIRED_VOLTAGE_CURRENT',
          maxIntegratedGapSeconds: 120,
          points: operationalTotalEnergy,
        },
        operationalTotalVoltage: {
          unit: 'V',
          semantics: 'REPRESENTATIVE_A_B_BUS_VOLTAGE_FROM_OPERATIONAL_INPUTS',
          ...operationalTotalVoltage,
        },
      },
      { headers: { 'Cache-Control': 'private, no-store' } },
    );
  } catch {
    return Response.json({ error: 'SNMP_HISTORY_UNAVAILABLE' }, { status: 503 });
  }
}
