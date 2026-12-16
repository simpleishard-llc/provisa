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
// standard plugin set, default inflection) plus @graphile/pg-aggregates for the aggregate forms and
// postgraphile-plugin-connection-filter for the nested comparison's ranges (a trip id from, dates
// between, a zone id after; the core condition argument tests equality alone), with its filter
// through a relationship on (connectionFilterRelations: the zones with a trip in a range), over the
// bench PostgreSQL database's public schema. The bench tables carry no foreign key, so
// postgraphile.tags.json5 declares the relationships Provisa and Hasura register in their own
// metadata as smart tags.
//
// Two switches (switches.mjs, REQ-2403), off unless the bench turns them on. BENCH_QUERY_LOG logs
// each operation through Grafast's execute middleware: PostGraphile has no query log of its own.
// BENCH_GOVERNANCE takes a request's role from its x-role header into the PostgreSQL role the
// statement runs as, PostGraphile's documented way to govern: the row-level security policy and the
// column grant of that role are in the database (configurations.restricted_sql).
import { PgAggregatesPreset } from "@graphile/pg-aggregates";
import { makePgService } from "postgraphile/adaptors/pg";
import { PostGraphileAmberPreset } from "postgraphile/presets/amber";
import { PostGraphileConnectionFilterPreset } from "postgraphile-plugin-connection-filter";
import { makePgSmartTagsFromFilePlugin } from "postgraphile/utils";
import { logQuery, roleOf, switchOn } from "./switches.mjs";

const connectionString = process.env.DATABASE_URL;
if (!connectionString) {
  throw new Error("DATABASE_URL is not set: PostGraphile has no database to serve");
}

// Each PM2 instance's pool: the bench sizes it so the instances together hold the pool the other
// products hold (REQ-2396, amended 81c82cd1a7; start.sh refuses to start without it).
const poolMax = Number(process.env.BENCH_POOL_MAX);
if (!Number.isInteger(poolMax) || poolMax < 1) {
  throw new Error(`BENCH_POOL_MAX is "${process.env.BENCH_POOL_MAX}": expected a whole number of connections`);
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
  extends: [PostGraphileAmberPreset, PgAggregatesPreset, PostGraphileConnectionFilterPreset],
  plugins: [
    makePgSmartTagsFromFilePlugin(new URL("./postgraphile.tags.json5", import.meta.url).pathname),
    ...(switchOn("BENCH_QUERY_LOG") ? [queryLogPlugin] : []),
  ],
  pgServices: [makePgService({ connectionString, schemas: ["public"], poolConfig: { max: poolMax } })],
  schema: { connectionFilterRelations: true },
  grafserv: { host: "0.0.0.0", port: 5678, graphiql: false, watch: false },
  grafast: { explain: false, ...(governed ? { context: governedContext } : {}) },
};

export default preset;
