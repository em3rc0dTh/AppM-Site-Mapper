import { MongoClient } from 'mongodb';

const APPLY = process.argv.includes('--apply');
const uri =
  process.env.MONGODB_URI?.trim() ||
  'mongodb://127.0.0.1:27017/?replicaSet=rs0&directConnection=true';
const dbName = process.env.MONGODB_DB_NAME?.trim() || 'seed-01';

const TARGETS = [
  { chassis: 'QDF-2 Chassis', device: 'BDFB QDF-2' },
  { chassis: 'QDF-4 Chassis', device: 'BDFB QDF-4' },
  { chassis: 'QDF-5 Chassis', device: 'BDFB QDF-5' },
];

function nextTimestamp(previous) {
  const now = Date.now();
  const prior = Date.parse(previous ?? '');
  return new Date(Math.max(now, Number.isFinite(prior) ? prior + 1 : 0)).toISOString();
}

const client = new MongoClient(uri);
await client.connect();

try {
  const topology = client.db(dbName).collection('topology_nodes');
  const resolved = [];

  for (const target of TARGETS) {
    const chassis = await topology
      .find({
        name: target.chassis,
        kind: 'EQUIPMENT',
        equipmentType: 'CHASSIS',
        lifecycle: 'ACTIVE',
      })
      .project({
        _id: 0,
        id: 1,
        name: 1,
        deviceId: 1,
        pinned: 1,
        revision: 1,
        updatedAt: 1,
      })
      .toArray();

    if (chassis.length !== 1) {
      throw new Error(
        `Expected exactly one active CHASSIS named ${target.chassis}; found ${chassis.length}`,
      );
    }

    const node = chassis[0];
    const device = await topology.findOne(
      {
        id: node.deviceId,
        name: target.device,
        kind: 'DEVICE',
        deviceType: 'BDFB',
        lifecycle: 'ACTIVE',
      },
      { projection: { _id: 0, id: 1, name: 1, deviceType: 1 } },
    );

    if (!device) {
      throw new Error(
        `${target.chassis} is not attached to expected BDFB device ${target.device}`,
      );
    }

    if (!Number.isSafeInteger(node.revision) || node.revision < 0) {
      throw new Error(`${target.chassis} has an invalid topology revision`);
    }

    resolved.push({ node, device });
  }

  console.log(`Database: ${dbName}`);
  console.log(`Mode: ${APPLY ? 'APPLY' : 'DRY-RUN'}`);

  for (const { node, device } of resolved) {
    console.log(
      `${node.name} -> ${device.name} | pinned=${Boolean(node.pinned)} | revision=${node.revision}`,
    );
  }

  if (!APPLY) {
    console.log('\nNo changes made. Re-run with --apply to pin these three chassis globally.');
  } else {
    const session = client.startSession();
    try {
      await session.withTransaction(async () => {
        for (const { node } of resolved) {
          if (node.pinned === true) continue;

          const result = await topology.updateOne(
            { id: node.id, revision: node.revision },
            {
              $set: {
                pinned: true,
                updatedAt: nextTimestamp(node.updatedAt),
              },
              $inc: { revision: 1 },
            },
            { session },
          );

          if (result.matchedCount !== 1 || result.modifiedCount !== 1) {
            throw new Error(`Topology version conflict while pinning ${node.name}`);
          }
        }
      });
    } finally {
      await session.endSession();
    }

    const after = await topology
      .find({ id: { $in: resolved.map(({ node }) => node.id) } })
      .project({ _id: 0, name: 1, pinned: 1, revision: 1, updatedAt: 1 })
      .sort({ name: 1 })
      .toArray();

    if (after.length !== 3 || after.some((node) => node.pinned !== true)) {
      throw new Error('Post-apply verification failed');
    }

    console.log('\nApplied and verified:');
    for (const node of after) {
      console.log(`${node.name} | pinned=${node.pinned} | revision=${node.revision}`);
    }
  }
} finally {
  await client.close();
}
