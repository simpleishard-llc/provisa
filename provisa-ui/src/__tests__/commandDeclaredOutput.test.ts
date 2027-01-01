// Copyright (c) 2026 Kenneth Stott
// Canary: a4c2d9e1-58b7-4f0a-b6c3-2d7e9f10b85c
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-1159, REQ-2001: what the Commands form declares a command returns.

import { describe, expect, it } from "vitest";
import { declaredOutput } from "../pages/commands/types";

const column = { name: "total", type: "numeric" };

describe("the output a command's form declares", () => {
  it("a command returning a registered table declares no columns, not that it returns nothing", () => {
    expect(
      declaredOutput({ returnSchemaMode: "table", returns: "s1.public.t", outputColumns: [] }),
    ).toBeNull();
  });

  it.each(["table", "dataset"] as const)("no table and no columns is nothing (%s)", (mode) => {
    const form = { returnSchemaMode: mode, returns: "", outputColumns: [{ name: " ", type: "" }] };
    expect(declaredOutput(form)).toEqual([]);
  });

  it("the named columns are the output", () => {
    const form = { returnSchemaMode: "dataset" as const, returns: "", outputColumns: [column] };
    expect(declaredOutput(form)).toEqual([column]);
  });
});
