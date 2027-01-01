// Copyright (c) 2026 Kenneth Stott
// Canary: 1af2f9af-91c5-442d-b5ab-58d959077fdc
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2492: the picker labels each type by the reach the server computes for it on the engine
// serving the org (source_type_reach): LIVE, PUSH or PULL. No type is classed by a special case
// in the UI.
import { describe, it, expect } from "vitest";
import type { SourceReach } from "../../../api/admin";
import { reachInfoFor, reachSuffix, withoutFreshness } from "../sourceHelpers";
import { emptySourceForm } from "../sourceSeed";

const reach = (engine: string): SourceReach => ({
  engine,
  engines: [
    {
      key: "duckdb",
      label: "DuckDB",
      live_source_types: ["postgresql", "files", "csv"],
      reachable_source_types: ["postgresql", "files", "csv", "kafka", "ingest", "rss", "qdrant"],
      source_type_reach: {
        postgresql: "live",
        files: "live",
        csv: "live",
        kafka: "push",
        ingest: "push",
        rss: "push",
        qdrant: "live",
      },
    },
    {
      key: "snowflake",
      label: "Snowflake",
      live_source_types: ["csv"],
      reachable_source_types: ["postgresql", "files", "csv", "kafka", "ingest", "rss", "qdrant"],
      source_type_reach: {
        postgresql: "pull",
        files: "pull",
        csv: "live",
        kafka: "push",
        ingest: "push",
        rss: "push",
        qdrant: "live",
      },
    },
  ],
});

describe("the reach label of a source type", () => {
  it.each(["kafka", "ingest", "rss"])("%s, written by its own process, is PUSH", (t) => {
    const info = reachInfoFor(t, reach("duckdb"));
    expect(info.tag).toBe("push");
    expect(info.selectable).toBe(true);
    expect(reachSuffix(info)).toBe(" · PUSH");
  });

  it("a type the engine reads in place is LIVE", () => {
    const info = reachInfoFor("postgresql", reach("duckdb"));
    expect(info.tag).toBe("live");
    expect(reachSuffix(info)).toBe(" · LIVE");
  });

  it("a type Provisa keeps a refreshed copy of is PULL, with the engines that read it live", () => {
    const info = reachInfoFor("postgresql", reach("snowflake"));
    expect(info.tag).toBe("pull");
    expect(info.selectable).toBe(true);
    expect(reachSuffix(info)).toBe(" · PULL");
    expect(info.liveEngines).toEqual(["DuckDB"]);
  });

  it("a live-only type (qdrant) is LIVE as the server says, never a copy", () => {
    expect(reachInfoFor("qdrant", reach("snowflake")).tag).toBe("live");
  });

  // Kaggle's special case is gone: its staged files are a files source, labelled as one.
  it("Kaggle is labelled as the files source it stages, on each engine", () => {
    expect(reachInfoFor("kaggle", reach("duckdb"))).toEqual(reachInfoFor("files", reach("duckdb")));
    expect(reachInfoFor("kaggle", reach("snowflake")).tag).toBe("pull");
  });

  it("is not labelled before the reach is read", () => {
    const info = reachInfoFor("kafka", null);
    expect(info.tag).toBeNull();
    expect(info.selectable).toBe(true);
    expect(reachSuffix(info)).toBe("");
  });

  it("a type the engine does not reach cannot be picked", () => {
    const info = reachInfoFor("oracle", reach("duckdb"));
    expect(info.tag).toBe("unreachable");
    expect(info.selectable).toBe(false);
  });
});

// A form switched to a pushed type keeps none of the replica and freshness settings the type it
// replaces held: they are not shown for a pushed type, so they would be saved unseen.
describe("a form switched to a pushed type", () => {
  it("drops the replica and freshness settings and keeps the rest", () => {
    const pg = {
      ...emptySourceForm(),
      type: "postgresql",
      host: "db",
      cacheTtl: "60",
      replicate: 300,
      loadProtected: true,
      offPeakWindow: "01:00-05:00",
      sentinelPath: "https://example.com/_SUCCESS",
      freshnessGate: true,
    };
    const kafka = withoutFreshness({ ...pg, type: "kafka" });
    expect(kafka).toEqual({
      ...pg,
      type: "kafka",
      replicate: null,
      loadProtected: false,
      offPeakWindow: "",
      sentinelPath: "",
      freshnessGate: false,
    });
  });
});
