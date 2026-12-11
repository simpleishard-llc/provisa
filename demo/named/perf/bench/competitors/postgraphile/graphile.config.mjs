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
import { PgAggregatesPreset } from "@graphile/pg-aggregates";
import { makePgService } from "postgraphile/adaptors/pg";
import { PostGraphileAmberPreset } from "postgraphile/presets/amber";
import { makePgSmartTagsFromFilePlugin } from "postgraphile/utils";

const connectionString = process.env.DATABASE_URL;
if (!connectionString) {
  throw new Error("DATABASE_URL is not set: PostGraphile has no database to serve");
}

/** @type {GraphileConfig.Preset} */
const preset = {
  extends: [PostGraphileAmberPreset, PgAggregatesPreset],
  plugins: [makePgSmartTagsFromFilePlugin(new URL("./postgraphile.tags.json5", import.meta.url).pathname)],
  pgServices: [makePgService({ connectionString, schemas: ["public"] })],
  grafserv: { host: "0.0.0.0", port: 5678, graphiql: false, watch: false },
  grafast: { explain: false },
};

export default preset;
