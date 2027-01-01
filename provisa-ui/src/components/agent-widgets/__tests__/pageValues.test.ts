// Copyright (c) 2026 Kenneth Stott
// Canary: e4a91c06-7b2f-4d58-b3e0-18c6f5a2d973
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2465 (A FILTER IS A PAGE VALUE): the page values a page is shown with.

import { describe, expect, it } from "vitest";
import { keptValues } from "../pageValues";

describe("the page values kept with results", () => {
  it("are put over the opening ones", () => {
    expect(keptValues({ region: "east", period: null }, { region: "west" })).toEqual({
      region: "west",
      period: null,
    });
  });

  it("keep only those the page still sets, once a filter is taken out or renamed", () => {
    expect(keptValues({ area: "east" }, { region: "west", area: "north" })).toEqual({
      area: "north",
    });
  });

  it("are the opening ones where none were kept", () => {
    expect(keptValues({ region: "east" }, undefined)).toEqual({ region: "east" });
  });
});
