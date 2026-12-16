// Copyright (c) 2026 Kenneth Stott
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.
//
// Apollo Server 5 with hand-written resolvers over Prisma (REQ-2396): the perf bench's
// hand-written-resolver baseline, reported apart from the products that generate their API, as
// "Apollo Server + Prisma". It serves the bench tables (orders, order_items, taxi_zones,
// taxi_trips, and the nested comparison's bench_parents and bench_children) under the Prisma
// models' own names (schema.graphql), one straightforward resolver per table: a list with Prisma's
// filters, an order and a limit, a lookup by primary key, and the aggregates the bench forms ask for.
//
// Relations are loaded as Prisma's documentation gives for GraphQL resolvers (REQ-2396, amended
// 2026-12-15: its relation loading by join where it is generally available, its batching of related
// reads otherwise). Its join strategy (relationLoadStrategy) is still behind the relationJoins
// preview feature in Prisma 7.10.1, so a list relation is read through the fluent API on its
// parent's findUnique, and a parent row by its findUnique: Prisma's dataloader batches the
// findUnique calls of one tick into one query, so a level of a nested form is one statement however
// many parents it has, and no statement is per row. The aggregate of each of many zones' trips is
// one groupBy over all of them (totalsOf). No SQL is written by hand.
//
// No response cache is configured (the bench reports the cached figure NA), and usage and schema
// reporting are off.
//
// Two switches (switches.mjs, REQ-2403), off unless the bench turns them on. BENCH_QUERY_LOG logs
// each operation from a plugin, Apollo Server's documented way to log requests. BENCH_GOVERNANCE
// takes a request's role from its x-role header; the resolvers then give the restricted role the
// card-paid trips only, with the fare null.
import { ApolloServer } from "@apollo/server";
import {
  ApolloServerPluginLandingPageDisabled,
  ApolloServerPluginSchemaReportingDisabled,
  ApolloServerPluginUsageReportingDisabled,
} from "@apollo/server/plugin/disabled";
import { startStandaloneServer } from "@apollo/server/standalone";
import { PrismaPg } from "@prisma/adapter-pg";
import { PrismaClient } from "@prisma/client";
import { readFileSync } from "node:fs";
import { GraphQLError, GraphQLScalarType, Kind } from "graphql";
import { logQuery, roleOf, switchOn } from "./switches.mjs";

const connectionString = process.env.DATABASE_URL;
if (!connectionString) {
  throw new Error("DATABASE_URL is not set: Apollo Server + Prisma has no database to serve");
}
const port = Number(process.env.PORT ?? "4000"); // the port the bench maps; 4000 is Apollo's own

// Each PM2 instance's pool: the bench sizes it so the instances together hold the pool the other
// products hold (REQ-2396, amended 81c82cd1a7; start.sh refuses to start without it).
const poolMax = Number(process.env.BENCH_POOL_MAX);
if (!Number.isInteger(poolMax) || poolMax < 1) {
  throw new Error(`BENCH_POOL_MAX is "${process.env.BENCH_POOL_MAX}": expected a whole number of connections`);
}
const prisma = new PrismaClient({ adapter: new PrismaPg({ connectionString, max: poolMax }) });

// ------------------------------------------------------------------------------------------------
// Scalars: bigint and numeric as strings (exact, as PostGraphile sends them), date and timestamp in
// PostgreSQL's text form.
// ------------------------------------------------------------------------------------------------

function parseLiteralWith(parse) {
  return (ast) => {
    if (ast.kind !== Kind.INT && ast.kind !== Kind.STRING && ast.kind !== Kind.FLOAT) {
      throw new GraphQLError(`expected a number or a string, got ${ast.kind}`);
    }
    return parse(ast.value);
  };
}

const BigIntScalar = new GraphQLScalarType({
  name: "BigInt",
  description: "PostgreSQL bigint, sent as a string",
  serialize: (v) => v.toString(),
  parseValue: (v) => BigInt(v),
  parseLiteral: parseLiteralWith((v) => BigInt(v)),
});

const DecimalScalar = new GraphQLScalarType({
  name: "Decimal",
  description: "PostgreSQL numeric, sent as a string at full precision",
  serialize: (v) => v.toString(),
  parseValue: (v) => String(v),
  parseLiteral: parseLiteralWith((v) => String(v)),
});

const DateScalar = new GraphQLScalarType({
  name: "Date",
  description: "PostgreSQL date, YYYY-MM-DD",
  serialize: (v) => v.toISOString().slice(0, 10),
});

/** A timestamp without time zone given as text (``2024-01-02T00:00:00``): Prisma reads and writes
 * such a column as UTC. */
function timestampOf(text) {
  const at = new Date(/[zZ]|[+-]\d\d:?\d\d$/.test(text) ? text : `${text}Z`);
  if (Number.isNaN(at.getTime())) throw new GraphQLError(`"${text}" is not a timestamp`);
  return at;
}

const TimestampScalar = new GraphQLScalarType({
  name: "Timestamp",
  description: "PostgreSQL timestamp without time zone, as Prisma reads it (millisecond precision)",
  serialize: (v) => v.toISOString().slice(0, -1).replace("T", " "),
  parseValue: (v) => timestampOf(String(v)),
  parseLiteral: (ast) => {
    if (ast.kind !== Kind.STRING) throw new GraphQLError(`expected a string, got ${ast.kind}`);
    return timestampOf(ast.value);
  },
});

// ------------------------------------------------------------------------------------------------
// The schema and its relations
// ------------------------------------------------------------------------------------------------

const typeDefs = readFileSync(new URL("./schema.graphql", import.meta.url), "utf8");

// Each model's primary key.
const KEYS = {
  orders: "order_id",
  order_items: "item_id",
  taxi_zones: "location_id",
  taxi_trips: "trip_id",
  bench_parents: "parent_id",
  bench_children: "child_id",
};

// Each GraphQL type's relation fields, each the name of a Prisma relation (relate.mjs): a list of
// the child model's rows, or one row of it by the type's own ``column``.
const RELATIONS = {
  orders: { order_items: { child: "order_items" } },
  order_items: { order: { child: "orders", column: "order_id" } },
  taxi_zones: { taxi_trips: { child: "taxi_trips" }, dropoff_trips: { child: "taxi_trips" } },
  taxi_trips: {
    pickup_zone: { child: "taxi_zones", column: "pickup_zone_id" },
    dropoff_zone: { child: "taxi_zones", column: "dropoff_zone_id" },
  },
  bench_parents: { children: { child: "bench_children" } },
  bench_children: { parent: { child: "bench_parents", column: "of_parent" } },
};

// ------------------------------------------------------------------------------------------------
// The restricted role (BENCH_GOVERNANCE)
// ------------------------------------------------------------------------------------------------

const governed = switchOn("BENCH_GOVERNANCE");

/** The row filter of ``role`` on a model: card-paid trips for the restricted role, else none. */
function rowFilter(model, role) {
  return role !== null && model === "taxi_trips" ? { payment_type: 1 } : null;
}

// ------------------------------------------------------------------------------------------------
// Prisma arguments from GraphQL arguments
// ------------------------------------------------------------------------------------------------

/** A list's where as Prisma takes it: each column's filter as given, a relation's ``some`` with
 * the child's row filter in it too, and the role's row filter beside them. */
function whereOf(where, model, role) {
  const parts = [];
  if (where) {
    const own = {};
    for (const [field, test] of Object.entries(where)) {
      const related = RELATIONS[model]?.[field];
      own[field] = related ? { some: whereOf(test.some, related.child, role) ?? {} } : { ...test };
    }
    parts.push(own);
  }
  const filter = rowFilter(model, role);
  if (filter) parts.push(filter);
  if (parts.length === 0) return undefined;
  return parts.length === 1 ? parts[0] : { AND: parts };
}

/** A list's Prisma arguments: its where, its order (one object a column, in the order given) and
 * its limit. */
function listArgs(args, model, role) {
  const out = {};
  const where = whereOf(args.where, model, role);
  if (where) out.where = where;
  if (args.order_by) {
    out.orderBy = [args.order_by]
      .flat()
      .flatMap((by) => Object.entries(by).map(([column, direction]) => ({ [column]: direction })));
  }
  if (args.limit != null) out.take = args.limit;
  return out;
}

// ------------------------------------------------------------------------------------------------
// Resolvers
// ------------------------------------------------------------------------------------------------

function table(model) {
  const key = KEYS[model];
  return {
    list: (_p, args, { role }) => prisma[model].findMany(listArgs(args, model, role)),
    byPk: (_p, args, { role }) =>
      prisma[model].findUnique({ where: { [key]: args[key], ...rowFilter(model, role) } }),
  };
}

/** The resolver of relation ``field`` of ``model``: a list through the fluent API on the parent's
 * findUnique, one row by its findUnique; Prisma's dataloader batches either over the parents. */
function relation(model, field) {
  const { child, column } = RELATIONS[model][field];
  if (column === undefined) {
    const key = KEYS[model];
    return (parent, args, { role }) =>
      prisma[model].findUnique({ where: { [key]: parent[key] } })[field](listArgs(args, child, role));
  }
  const key = KEYS[child];
  return (parent) => (parent[column] == null ? null : prisma[child].findUnique({ where: { [key]: parent[column] } }));
}

/** The count and the total of each zone's trips, as the role reads them: the zones asked for in
 * one tick are one groupBy (Prisma's aggregate of many parents' children in one statement). */
function totalsOf(role) {
  let waiting = null;
  const answer = (row) => ({
    count: row ? row._count._all : 0,
    sum: { total_amount: row ? row._sum.total_amount : null },
  });
  async function load(batch) {
    const where = whereOf({ pickup_zone_id: { in: [...batch.keys()] } }, "taxi_trips", role);
    try {
      const rows = await prisma.taxi_trips.groupBy({
        by: ["pickup_zone_id"],
        where,
        _count: { _all: true },
        _sum: { total_amount: true },
      });
      const byZone = new Map(rows.map((r) => [r.pickup_zone_id, r]));
      for (const [zone, held] of batch) held.resolve(answer(byZone.get(zone)));
    } catch (error) {
      for (const held of batch.values()) held.reject(error);
    }
  }
  return (zone) => {
    if (waiting === null) {
      waiting = new Map();
      const batch = waiting;
      process.nextTick(() => {
        waiting = null;
        load(batch);
      });
    }
    if (!waiting.has(zone)) {
      const held = {};
      held.promise = new Promise((resolve, reject) => Object.assign(held, { resolve, reject }));
      waiting.set(zone, held);
    }
    return waiting.get(zone).promise;
  };
}

const orders = table("orders");
const orderItems = table("order_items");
const zones = table("taxi_zones");
const trips = table("taxi_trips");
const parents = table("bench_parents");

const resolvers = {
  BigInt: BigIntScalar,
  Decimal: DecimalScalar,
  Date: DateScalar,
  Timestamp: TimestampScalar,
  Query: {
    orders: orders.list,
    orders_by_pk: orders.byPk,
    orders_aggregate: async () => {
      const a = await prisma.orders.aggregate({ _count: { _all: true }, _sum: { amount: true } });
      return { count: a._count._all, sum: { amount: a._sum.amount } };
    },
    order_items: orderItems.list,
    order_items_by_pk: orderItems.byPk,
    taxi_zones: zones.list,
    taxi_zones_by_pk: zones.byPk,
    taxi_trips: trips.list,
    taxi_trips_by_pk: trips.byPk,
    taxi_trips_aggregate: async (_p, _a, { role }) => {
      const where = rowFilter("taxi_trips", role) ?? undefined;
      const a = await prisma.taxi_trips.aggregate({ where, _count: { _all: true }, _sum: { total_amount: true } });
      return { count: a._count._all, sum: { total_amount: a._sum.total_amount } };
    },
    bench_parents: parents.list,
  },
  ...Object.fromEntries(
    Object.entries(RELATIONS).map(([model, fields]) => [
      model,
      Object.fromEntries(Object.keys(fields).map((f) => [f, relation(model, f)])),
    ]),
  ),
};
resolvers.taxi_zones.taxi_trips_aggregate = (zone, _a, { totals }) => totals(zone.location_id);

// The masked column: the restricted role reads every fare as null.
if (governed) {
  resolvers.taxi_trips.fare_amount = (trip, _a, { role }) => (role === null ? trip.fare_amount : null);
}

const queryLogPlugin = {
  async requestDidStart() {
    const started = performance.now();
    return {
      async willSendResponse({ request, contextValue }) {
        logQuery({
          role: contextValue.role,
          operationName: request.operationName ?? null,
          query: request.query,
          variables: request.variables ?? null,
          ms: performance.now() - started,
        });
      },
    };
  },
};

/** A request's context: its role, and the batch of its zones' totals. */
function contextOf(role) {
  return { role, totals: totalsOf(role) };
}

const server = new ApolloServer({
  typeDefs,
  resolvers,
  plugins: [
    ApolloServerPluginLandingPageDisabled(),
    ApolloServerPluginUsageReportingDisabled(),
    ApolloServerPluginSchemaReportingDisabled(),
    ...(switchOn("BENCH_QUERY_LOG") ? [queryLogPlugin] : []),
  ],
});

const { url } = await startStandaloneServer(server, {
  listen: { host: "0.0.0.0", port },
  context: governed ? async ({ req }) => contextOf(roleOf(req.headers["x-role"])) : async () => contextOf(null),
});
console.log(`Apollo Server + Prisma listening at ${url}`);
