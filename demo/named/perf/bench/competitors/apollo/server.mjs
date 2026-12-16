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
// taxi_trips) under the Prisma models' own names, one straightforward resolver per table: a list
// with equality filters, an order and a limit, a lookup by primary key, and the aggregate each
// dataset's bench form asks for.
//
// A nested selection is loaded through Prisma `include`, built from the selection set, with the
// join relation load strategy: the parent and its relations are one SQL statement, so a nested form
// issues no per-row query. A relation field never queries on its own: it reads what the include
// loaded, and a parent loaded without it is an error.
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
import { GraphQLError, GraphQLScalarType, Kind, getNamedType, isListType } from "graphql";
import { getArgumentValues } from "graphql/execution/values.js";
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

const TimestampScalar = new GraphQLScalarType({
  name: "Timestamp",
  description: "PostgreSQL timestamp without time zone, as Prisma reads it (millisecond precision)",
  serialize: (v) => v.toISOString().slice(0, -1).replace("T", " "),
});

// ------------------------------------------------------------------------------------------------
// The schema
// ------------------------------------------------------------------------------------------------

const typeDefs = `#graphql
  scalar BigInt
  scalar Decimal
  scalar Date
  scalar Timestamp

  enum order_by { asc desc }

  type orders {
    order_id: BigInt!
    customer_id: BigInt!
    sales_rep_id: BigInt!
    warehouse_id: Int!
    region: String!
    country: String!
    order_date: Date!
    ship_date: Date!
    delivery_date: Date!
    channel: String!
    amount: Decimal!
    discount: Decimal!
    tax: Decimal!
    shipping_cost: Decimal!
    currency: String!
    payment_method: String!
    payment_status: String!
    status: String!
    priority: String!
    customer_segment: String!
    device_type: String!
    promo_code: String
    created_at: Date!
    updated_at: Date!
    fulfillment_days: Int!
    notes: String
    order_items(where: order_items_where, order_by: order_items_order_by, limit: Int): [order_items!]!
  }
  input orders_where { order_id: BigInt, customer_id: BigInt, region: String, status: String }
  input orders_order_by { order_id: order_by, customer_id: order_by, amount: order_by }
  type orders_sum { amount: Decimal }
  type orders_aggregate { count: Int!, sum: orders_sum! }

  type order_items {
    item_id: BigInt!
    order_id: BigInt!
    sku: String!
    product_name: String!
    category: String!
    subcategory: String!
    quantity: Int!
    unit_price: Decimal!
    discount_pct: Decimal!
    line_total: Decimal!
    cost_of_goods: Decimal!
    margin: Decimal!
    supplier_id: Int!
    warehouse_id: Int!
    backorder_flag: Boolean!
    lead_time_days: Int!
    order: orders!
  }
  input order_items_where { item_id: BigInt, order_id: BigInt, sku: String }
  input order_items_order_by { item_id: order_by, order_id: order_by }

  type taxi_zones {
    location_id: Int!
    borough: String
    zone: String
    service_zone: String
    taxi_trips(where: taxi_trips_where, order_by: taxi_trips_order_by, limit: Int): [taxi_trips!]!
  }
  input taxi_zones_where { location_id: Int, borough: String, zone: String }
  input taxi_zones_order_by { location_id: order_by }

  type taxi_trips {
    trip_id: Int!
    vendor_id: Int
    pickup_datetime: Timestamp
    dropoff_datetime: Timestamp
    passenger_count: Int
    trip_distance: Decimal
    ratecode_id: Int
    store_and_fwd_flag: String
    pickup_zone_id: Int
    dropoff_zone_id: Int
    payment_type: Int
    fare_amount: Decimal
    extra: Decimal
    mta_tax: Decimal
    tip_amount: Decimal
    tolls_amount: Decimal
    improvement_surcharge: Decimal
    total_amount: Decimal
    congestion_surcharge: Decimal
    airport_fee: Decimal
    pickup_zone: taxi_zones
  }
  input taxi_trips_where { trip_id: Int, vendor_id: Int, pickup_zone_id: Int, dropoff_zone_id: Int }
  input taxi_trips_order_by { trip_id: order_by, pickup_datetime: order_by }
  type taxi_trips_sum { total_amount: Decimal }
  type taxi_trips_aggregate { count: Int!, sum: taxi_trips_sum! }

  type Query {
    orders(where: orders_where, order_by: orders_order_by, limit: Int): [orders!]!
    orders_by_pk(order_id: BigInt!): orders
    orders_aggregate: orders_aggregate!
    order_items(where: order_items_where, order_by: order_items_order_by, limit: Int): [order_items!]!
    order_items_by_pk(item_id: BigInt!): order_items
    taxi_zones(where: taxi_zones_where, order_by: taxi_zones_order_by, limit: Int): [taxi_zones!]!
    taxi_zones_by_pk(location_id: Int!): taxi_zones
    taxi_trips(where: taxi_trips_where, order_by: taxi_trips_order_by, limit: Int): [taxi_trips!]!
    taxi_trips_by_pk(trip_id: Int!): taxi_trips
    taxi_trips_aggregate: taxi_trips_aggregate!
  }
`;

// Each GraphQL type's relation fields: the field name is the Prisma relation's name.
const RELATIONS = {
  orders: ["order_items"],
  order_items: ["order"],
  taxi_zones: ["taxi_trips"],
  taxi_trips: ["pickup_zone"],
};

// ------------------------------------------------------------------------------------------------
// The restricted role (BENCH_GOVERNANCE)
// ------------------------------------------------------------------------------------------------

const governed = switchOn("BENCH_GOVERNANCE");

/** The row filter of ``role`` on a model: card-paid trips for the restricted role, else none. */
function rowFilter(typeName, role) {
  return role !== null && typeName === "taxi_trips" ? { payment_type: 1 } : null;
}

// ------------------------------------------------------------------------------------------------
// Prisma arguments from GraphQL arguments and the selection set
// ------------------------------------------------------------------------------------------------

/** A list's Prisma arguments: equality filters, one ordering, a limit, and the role's row filter. */
function listArgs(args, typeName, role) {
  const out = {};
  if (args.where) out.where = { ...args.where };
  if (args.order_by) {
    out.orderBy = Object.entries(args.order_by).map(([column, direction]) => ({ [column]: direction }));
  }
  if (args.limit != null) out.take = args.limit;
  const filter = rowFilter(typeName, role);
  if (filter) out.where = { ...out.where, ...filter };
  return out;
}

/** The field nodes selected under ``nodes``, fragments followed. */
function selectedFields(nodes, fragments, out = []) {
  for (const node of nodes) {
    for (const sel of node.selectionSet?.selections ?? []) {
      if (sel.kind === Kind.FIELD) out.push(sel);
      else if (sel.kind === Kind.INLINE_FRAGMENT) selectedFields([sel], fragments, out);
      else if (sel.kind === Kind.FRAGMENT_SPREAD) selectedFields([fragments[sel.name.value]], fragments, out);
    }
  }
  return out;
}

/** The Prisma include for a selection of ``typeName``, nested relations included. */
function includeFor(info, typeName, nodes, role) {
  const type = info.schema.getType(typeName);
  const fields = type.getFields();
  const include = {};
  for (const node of selectedFields(nodes, info.fragments)) {
    const name = node.name.value;
    if (!RELATIONS[typeName].includes(name)) continue;
    if (name in include) {
      throw new GraphQLError(`${typeName}.${name} is selected more than once; select it once`);
    }
    const def = fields[name];
    const args = getArgumentValues(def, node, info.variableValues);
    const child = getNamedType(def.type).name;
    const nested = includeFor(info, child, [node], role);
    const many = isListType(def.type.ofType ?? def.type);
    const spec = many ? listArgs(args, child, role) : {};
    if (Object.keys(nested).length) spec.include = nested;
    include[name] = Object.keys(spec).length ? spec : true;
  }
  return include;
}

/** A root resolver's Prisma query arguments: its own plus the include its selection needs. */
function query(info, own, role) {
  const include = includeFor(info, getNamedType(info.returnType).name, info.fieldNodes, role);
  return Object.keys(include).length ? { ...own, include, relationLoadStrategy: "join" } : own;
}

function relation(typeName, name) {
  return (parent) => {
    if (!(name in parent)) {
      throw new GraphQLError(`${typeName}.${name} was not loaded with its parent`);
    }
    return parent[name];
  };
}

// ------------------------------------------------------------------------------------------------
// Resolvers
// ------------------------------------------------------------------------------------------------

function table(model, key) {
  return {
    list: (_p, args, { role }, info) => prisma[model].findMany(query(info, listArgs(args, model, role), role)),
    byPk: (_p, args, { role }, info) =>
      prisma[model].findUnique(query(info, { where: { [key]: args[key], ...rowFilter(model, role) } }, role)),
  };
}

const orders = table("orders", "order_id");
const orderItems = table("order_items", "item_id");
const zones = table("taxi_zones", "location_id");
const trips = table("taxi_trips", "trip_id");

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
  },
  ...Object.fromEntries(
    Object.entries(RELATIONS).map(([typeName, names]) => [
      typeName,
      Object.fromEntries(names.map((n) => [n, relation(typeName, n)])),
    ]),
  ),
};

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

const UNRESTRICTED = { role: null };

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
  context: governed ? async ({ req }) => ({ role: roleOf(req.headers["x-role"]) }) : async () => UNRESTRICTED,
});
console.log(`Apollo Server + Prisma listening at ${url}`);
