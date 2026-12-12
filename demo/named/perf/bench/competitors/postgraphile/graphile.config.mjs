// Copyright (c) 2026 Kenneth Stott
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.
//
// PostGraphile v5 for the perf bench's competitor comparison (REQ-2396): the Amber preset (the
// standard plugin set, default inflection) plus @graphile/pg-aggregates for the aggregate form,
// over the bench PostgreSQL database's public schema. The bench tables carry no foreign key, so
// postgraphile.tags.json5 declares taxi_trips.pickup_zone_id -> taxi_zones.location_id as a smart tag, the
// relationship Provisa and Hasura register in their own metadata.
//
// Two switches (switches.mjs, REQ-2403), off unless the bench turns them on. BENCH_QUERY_LOG logs
// each operation through Grafast's execute middleware: PostGraphile has no query log of its own.
// BENCH_GOVERNANCE takes a request's role from its x-role header into the PostgreSQL role the
// statement runs as, PostGraphile's documented way to govern: the row-level security policy and the
// column grant of that role are in the database (configurations.restricted_sql).
import { PgAggregatesPreset } from "@graphile/pg-aggregates";
import { makePgService } from "postgraphile/adaptors/pg";
import { PostGraphileAmberPreset } from "postgraphile/presets/amber";
import { makePgSmartTagsFromFilePlugin } from "postgraphile/utils";
import { logQuery, roleOf, switchOn } from "./switches.mjs";

const connectionString = process.env.DATABASE_URL;
if (!connectionString) {
  throw new Error("DATABASE_URL is not set: PostGraphile has no database to serve");
}

const governed = switchOn("BENCH_GOVERNANCE");

/** @type {GraphileConfig.Plugin} */
const queryLogPlugin = {
  name: "BenchQueryLogPlugin",
  version: "1.0.0",
  grafast: {
    middleware: {
      async execute(next, { args }) {
        const started = performance.now();
        const result = await next();
        logQuery({
          role: args.contextValue?.pgSettings?.role ?? null,
          operationName: args.operationName ?? null,
          query: args.document.loc.source.body,
          variables: args.variableValues ?? null,
          ms: performance.now() - started,
        });
        return result;
      },
    },
  },
};

function governedContext(requestContext) {
  const role = roleOf(requestContext.node?.req.headers["x-role"]);
  return role === null ? {} : { pgSettings: { role } };
}

/** @type {GraphileConfig.Preset} */
const preset = {
  extends: [PostGraphileAmberPreset, PgAggregatesPreset],
  plugins: [
    makePgSmartTagsFromFilePlugin(new URL("./postgraphile.tags.json5", import.meta.url).pathname),
    ...(switchOn("BENCH_QUERY_LOG") ? [queryLogPlugin] : []),
  ],
  pgServices: [makePgService({ connectionString, schemas: ["public"] })],
  grafserv: { host: "0.0.0.0", port: 5678, graphiql: false, watch: false },
  grafast: { explain: false, ...(governed ? { context: governedContext } : {}) },
};

export default preset;
