// Copyright (c) 2026 Kenneth Stott
// Canary: 1389520f-09f8-49c2-b8ea-bb58f20428ca
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-478: the explorer fills a root field's sample percentage with 50, not the Float default 1.5.
import { describe, expect, it } from "vitest";
import { GraphQLFloat, GraphQLInt, type GraphQLArgument } from "graphql";
import { explorerDefaultArgValue } from "../explorerArgDefaults";

const arg = (name: string, type: GraphQLArgument["type"]) =>
  ({ name, type }) as unknown as GraphQLArgument;

describe("explorer argument defaults (REQ-478)", () => {
  it("fills sample with 50 percent", () => {
    expect(explorerDefaultArgValue(null, arg("sample", GraphQLFloat), GraphQLFloat)).toEqual({
      kind: "FloatValue",
      value: "50",
    });
  });

  it("fills every other argument with its type's default", () => {
    expect(explorerDefaultArgValue(null, arg("limit", GraphQLInt), GraphQLInt)).toEqual({
      kind: "IntValue",
      value: "10",
    });
    expect(explorerDefaultArgValue(null, arg("weight", GraphQLFloat), GraphQLFloat)).toEqual({
      kind: "FloatValue",
      value: "1.5",
    });
  });
});
