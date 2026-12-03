// Copyright (c) 2026 SimpleIsHard LLC
// Canary: ebfffc49-b388-467d-918b-c1b0f0a3f0db
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// A split pane that stacks several lists (Commands: DB functions over webhooks) scrolls as one:
// each table keeps its natural height inside a list that scrolls vertically, so no list is
// squeezed to a header row with its rows out of reach.
import { describe, it, expect } from "vitest";
import { readFileSync } from "node:fs";
import { resolve } from "node:path";

const css = readFileSync(resolve(__dirname, "../App.css"), "utf8");

describe("split pane with stacked lists", () => {
  it("the list scrolls vertically when it holds more than one table", () => {
    expect(css).toMatch(
      /\.split-pane__list:has\(> \.table-scroll ~ \.table-scroll\)\s*\{[^}]*overflow-y:\s*auto/,
    );
  });

  it("each stacked table keeps its natural height", () => {
    expect(css).toMatch(
      /\.split-pane__list:has\(> \.table-scroll ~ \.table-scroll\) > \.table-scroll\s*\{[^}]*flex:\s*0 0 auto/,
    );
  });
});
