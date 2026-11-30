// Copyright (c) 2026 Kenneth Stott
// Canary: 5d1c8e24-7a3b-4f90-8c62-b0e4a9d73f15
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2277: the NL page's six answers fill the height below the question: the grid takes the rest
// of the Explore main column (flex, no fixed or capped height), two equal rows, and each panel
// scrolls inside itself. jsdom has no layout, so this asserts the stylesheet rules that make it so.

import { describe, it, expect } from "vitest";
import { readFileSync } from "node:fs";
import { resolve } from "node:path";

const css = readFileSync(resolve(__dirname, "../NlPage.css"), "utf8");
const wide = css.split("@media")[0];
const rule = (selector: string) => {
  const m = wide.match(new RegExp(`${selector.replace(/[.>]/g, "\\$&")}\\s*\\{([^}]*)\\}`));
  expect(m, `rule ${selector}`).not.toBeNull();
  return m![1];
};

describe("the NL page's panel grid", () => {
  it("takes all the remaining height under the question", () => {
    const grid = rule(".nl-main > .nl-branches");
    expect(grid).toMatch(/flex:\s*1 1 0/);
    expect(grid).toMatch(/min-height:\s*0/);
    expect(grid).toMatch(/grid-template-rows:\s*repeat\(2,\s*minmax\(0,\s*1fr\)\)/);
    expect(grid).toMatch(/repeat\(3,\s*minmax\(0,\s*1fr\)\)/);
  });

  it("has no fixed or capped height", () => {
    expect(css).not.toMatch(/max-height:\s*\d/);
    expect(css).not.toMatch(/(?<!-)height:\s*\d+px/);
  });

  it("does not scroll as a page at full width; the panels scroll inside themselves", () => {
    expect(rule(".nl-main")).toMatch(/overflow:\s*hidden/);
    const explore = readFileSync(resolve(__dirname, "../../components/explore/explore.css"), "utf8");
    expect(explore).toMatch(/\.result-panel__body\s*\{[^}]*overflow:\s*auto/);
  });
});
