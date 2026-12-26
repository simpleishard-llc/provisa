// Copyright (c) 2026 Kenneth Stott
// Canary: bfad42a7-6f60-4a33-bf0b-b450986bd902
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-947, REQ-2100, REQ-2267: a code source type, a built-in code type and a brand built on one
// show the reach the engine's CodeHost attach gives them, as the server states it.
import { describe, it, expect } from "vitest";
import type { SourceReach, SourceTypeReach } from "../../../api/admin";
import { reachInfoFor, reachSuffix } from "../sourceHelpers";

const CODE = ["python", "node", "go", "rust", "odata"];
const all = (r: SourceTypeReach) => Object.fromEntries(CODE.map((t) => [t, r]));

const reach = (engine: string): SourceReach => ({
  engine,
  engines: [
    {
      key: "duckdb",
      label: "DuckDB",
      live_source_types: CODE,
      dev_live_source_types: [],
      reachable_source_types: CODE,
      source_type_reach: all("live"),
    },
    {
      key: "clickhouse",
      label: "ClickHouse",
      live_source_types: [],
      dev_live_source_types: CODE,
      reachable_source_types: CODE,
      source_type_reach: all("live_dev"),
    },
    {
      key: "pg",
      label: "PostgreSQL",
      live_source_types: [],
      dev_live_source_types: CODE,
      identity_gated_source_types: CODE,
      reachable_source_types: CODE,
      source_type_reach: all("live_dev_identity"),
    },
    {
      key: "snowflake",
      label: "Snowflake",
      live_source_types: [],
      dev_live_source_types: [],
      reachable_source_types: CODE,
      source_type_reach: all("pull"),
    },
  ],
});

describe("the reach of a code source type", () => {
  it.each(["python", "odata", "sap"])("%s is live where the engine attaches it", (t) => {
    const info = reachInfoFor(t, reach("duckdb"));
    expect(info.tag).toBe("live");
    expect(info.selectable).toBe(true);
    expect(reachSuffix(info)).toBe(" · LIVE");
  });

  it.each(["python", "odata", "sap"])(
    "%s is live in dev mode on an engine that attaches dev-mode sources alone",
    (t) => {
      const info = reachInfoFor(t, reach("clickhouse"));
      expect(info.tag).toBe("liveDev");
      expect(info.selectable).toBe(true);
      expect(reachSuffix(info)).toBe(" · LIVE in dev mode");
    },
  );

  it.each(["python", "odata", "sap"])(
    "%s is live in dev mode, built sources needing the identity directory, on a pg engine without it",
    (t) => {
      const info = reachInfoFor(t, reach("pg"));
      expect(info.tag).toBe("liveDevIdentity");
      expect(info.selectable).toBe(true);
      expect(reachSuffix(info)).toBe(" · LIVE in dev mode");
    },
  );

  it.each(["python", "odata", "sap"])("%s is pulled where no engine attach reaches it", (t) => {
    const info = reachInfoFor(t, reach("snowflake"));
    expect(info.tag).toBe("pull");
    expect(reachSuffix(info)).toBe(" · PULL");
    expect(info.liveEngines).toEqual(["DuckDB"]);
  });
});
