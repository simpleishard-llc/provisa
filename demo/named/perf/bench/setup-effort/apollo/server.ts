// Copyright (c) 2026 SimpleIsHard LLC
// Canary: 37f56ab9-7de8-44d5-87fd-d1e9f16bd42e
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

import "dotenv/config";
import { ApolloServer } from "@apollo/server";
import { startStandaloneServer } from "@apollo/server/standalone";
import { PrismaPg } from "@prisma/adapter-pg";
import { PrismaClient } from "./generated/prisma/client";

const prisma = new PrismaClient({ adapter: new PrismaPg({ connectionString: process.env.DATABASE_URL }) });

const typeDefs = `#graphql
  type TaxiZone {
    location_id: Int!
    borough: String
    zone: String
    service_zone: String
    taxi_trips(limit: Int): [TaxiTrip!]!
  }
  type TaxiTrip {
    trip_id: Int!
    vendor_id: Int
    pickup_datetime: String
    dropoff_datetime: String
    passenger_count: Int
    trip_distance: String
    ratecode_id: Int
    store_and_fwd_flag: String
    pickup_zone_id: Int
    dropoff_zone_id: Int
    payment_type: Int
    fare_amount: String
    extra: String
    mta_tax: String
    tip_amount: String
    tolls_amount: String
    improvement_surcharge: String
    total_amount: String
    congestion_surcharge: String
    airport_fee: String
    pickup_zone: TaxiZone
  }
  type TripAggregate {
    count: Int!
    sum_total_amount: String
  }
  type Query {
    taxi_trip(trip_id: Int!): TaxiTrip
    taxi_trips(pickup_zone_id: Int, limit: Int): [TaxiTrip!]!
    taxi_zone(location_id: Int!): TaxiZone
    taxi_trips_aggregate(pickup_zone_id: Int): TripAggregate!
  }
`;

type Context = { role: string };

// The restricted role reads card-paid trips only.
const visible = (ctx: Context) => (ctx.role === "card_analyst" ? { payment_type: 1 } : {});

const resolvers = {
  Query: {
    taxi_trip: (_: unknown, a: { trip_id: number }, ctx: Context) =>
      prisma.taxi_trips.findFirst({ where: { trip_id: a.trip_id, ...visible(ctx) } }),
    taxi_trips: (_: unknown, a: { pickup_zone_id?: number; limit?: number }, ctx: Context) =>
      prisma.taxi_trips.findMany({
        where: { pickup_zone_id: a.pickup_zone_id, ...visible(ctx) },
        orderBy: { trip_id: "asc" },
        take: a.limit,
      }),
    taxi_zone: (_: unknown, a: { location_id: number }) =>
      prisma.taxi_zones.findUnique({ where: { location_id: a.location_id } }),
    taxi_trips_aggregate: async (_: unknown, a: { pickup_zone_id?: number }, ctx: Context) => {
      const r = await prisma.taxi_trips.aggregate({
        where: { pickup_zone_id: a.pickup_zone_id, ...visible(ctx) },
        _count: { _all: true },
        _sum: { total_amount: true },
      });
      return { count: r._count._all, sum_total_amount: r._sum.total_amount };
    },
  },
  TaxiZone: {
    taxi_trips: (z: { location_id: number }, a: { limit?: number }, ctx: Context) =>
      prisma.taxi_trips.findMany({
        where: { pickup_zone_id: z.location_id, ...visible(ctx) },
        orderBy: { trip_id: "asc" },
        take: a.limit,
      }),
  },
  TaxiTrip: {
    pickup_zone: (t: { pickup_zone_id: number | null }) =>
      t.pickup_zone_id === null ? null : prisma.taxi_zones.findUnique({ where: { location_id: t.pickup_zone_id } }),
  },
};

const server = new ApolloServer<Context>({ typeDefs, resolvers });
const { url } = await startStandaloneServer(server, {
  listen: { port: Number(process.env.PORT ?? 4000) },
  context: async ({ req }) => ({ role: String(req.headers["x-role"] ?? "admin") }),
});
console.log(`ready at ${url}`);
