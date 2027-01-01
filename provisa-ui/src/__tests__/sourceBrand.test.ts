// Copyright (c) 2026 Kenneth Stott
// Canary: 4f8a1d3c-7b26-4e59-9a0d-6c2e8b5f1d47
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-1923: a branded source is picked and shown by its brand, and registered and classified
// as the generic source that carries it.

import { describe, expect, it } from "vitest";
import {
  BRAND_AUTH,
  BRAND_SETUP,
  BRAND_TOKEN_HINT,
  SOURCE_TYPES,
} from "../pages/sources/constants";
import {
  backendType,
  carrierOf,
  reachInfoFor,
  sourceBrand,
  sourceTypeLabel,
  uiType,
} from "../pages/sources/sourceHelpers";
import type { SourceReach } from "../api/admin";

describe("branded source types", () => {
  it("offers GitHub and GitLab in the source picker", () => {
    expect(SOURCE_TYPES.find((s) => s.value === "github")?.label).toBe("GitHub");
    expect(SOURCE_TYPES.find((s) => s.value === "gitlab")?.label).toBe("GitLab");
  });

  it("classifies a brand as the backend type that carries it", () => {
    expect(backendType("github")).toBe("graphql_remote");
    expect(backendType("graphql")).toBe("graphql_remote");
    expect(backendType("postgresql")).toBe("postgresql");
  });

  it("offers Stripe, carried by the OpenAPI source", () => {
    expect(SOURCE_TYPES.find((s) => s.value === "stripe")?.label).toBe("Stripe");
    expect(backendType("stripe")).toBe("openapi");
    expect(carrierOf("stripe")).toBe("openapi");
    expect(carrierOf("github")).toBe("graphql");
    expect(carrierOf("openapi")).toBe("openapi");
    expect(sourceTypeLabel("openapi", '{"brand":"stripe"}')).toBe("Stripe");
    expect(sourceTypeLabel("openapi", "{}")).toBe("REST API (OpenAPI)");
  });

  // REQ-2265: governance catalogs read live, carried by the OpenAPI source.
  it.each([
    ["openmetadata", "OpenMetadata"],
    ["datahub", "DataHub"],
  ])("offers %s under Enterprise, carried by the OpenAPI source", (brand, label) => {
    expect(SOURCE_TYPES.find((s) => s.value === brand)).toMatchObject({
      label,
      category: "Enterprise",
    });
    expect(backendType(brand)).toBe("openapi");
    expect(carrierOf(brand)).toBe("openapi");
    expect(BRAND_AUTH[brand]).toBe("token");
    expect(BRAND_SETUP[brand].map((f) => [f.name, f.required])).toEqual([["base_url", true]]);
    expect(BRAND_TOKEN_HINT[brand]).toBe(`sourceFormFieldsExtended.${brand}TokenHint`);
    expect(sourceTypeLabel("openapi", JSON.stringify({ brand }))).toBe(label);
  });

  // REQ-2495: Looker, read for its metadata, carried by the OpenAPI source with an API key pair.
  it("offers Looker under Enterprise, carried by the OpenAPI source with client credentials", () => {
    expect(SOURCE_TYPES.find((s) => s.value === "looker")).toMatchObject({
      label: "Looker",
      category: "Enterprise",
    });
    expect(backendType("looker")).toBe("openapi");
    expect(carrierOf("looker")).toBe("openapi");
    expect(BRAND_AUTH.looker).toBe("client_credentials");
    expect(BRAND_SETUP.looker.map((f) => [f.name, f.required])).toEqual([["base_url", true]]);
    expect(sourceTypeLabel("openapi", JSON.stringify({ brand: "looker" }))).toBe("Looker");
  });

  it("shows a files source staged from a Kaggle dataset as Kaggle", () => {
    const staged = '{"kaggle_owner":"abecklas","kaggle_ref":"fifa-world-cup"}';
    expect(sourceTypeLabel("files", staged)).toBe("Kaggle");
    expect(sourceTypeLabel("files", "{}")).not.toBe("Kaggle");
    expect(sourceTypeLabel("files", '{"kaggle_owner":"abecklas"}')).not.toBe("Kaggle");
    // Not a brand carrier: the source stays a files source to register and edit.
    expect(sourceBrand(staged)).toBeNull();
    expect(backendType("kaggle")).toBe("kaggle");
  });

  it("still maps the plain remote GraphQL backend type to its own picker entry", () => {
    expect(uiType("graphql_remote")).toBe("graphql");
  });

  it("reads the brand a source row records", () => {
    expect(sourceBrand('{"brand":"github","namespace":"gh"}')).toBe("github");
    expect(sourceBrand('{"namespace":"shop"}')).toBeNull();
    expect(sourceBrand(null)).toBeNull();
    expect(sourceBrand('{"brand":"not-carried"}')).toBeNull();
  });

  it("shows a branded source by its brand and a plain one by its type", () => {
    expect(sourceTypeLabel("graphql_remote", '{"brand":"github"}')).toBe("GitHub");
    expect(sourceTypeLabel("graphql_remote", '{"brand":"gitlab"}')).toBe("GitLab");
    expect(backendType("gitlab")).toBe("graphql_remote");
    expect(sourceTypeLabel("graphql_remote", "{}")).toBe("GraphQL");
    expect(sourceTypeLabel("postgresql", null)).toBe("PostgreSQL");
  });

  it("is selectable wherever the remote GraphQL source is", () => {
    const engineState: SourceReach = {
      engine: "duckdb",
      engines: [
        {
          key: "duckdb",
          label: "DuckDB",
          live_source_types: [],
          reachable_source_types: ["graphql_remote"],
          source_type_reach: { graphql_remote: "pull" },
        },
      ],
    };
    expect(reachInfoFor("github", engineState)).toEqual(reachInfoFor("graphql", engineState));
    expect(reachInfoFor("github", engineState).selectable).toBe(true);
  });
});
