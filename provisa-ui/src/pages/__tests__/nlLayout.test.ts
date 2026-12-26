// Copyright (c) 2026 Kenneth Stott
// Canary: 5d1c8e24-7a3b-4f90-8c62-b0e4a9d73f15
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2465, REQ-2427: an agent's Results view, Ask your data's among them, is under one scroll: the
// question box, the answer, the queries. A long result scrolls inside its own card, so the queries stay within reach.

import { describe, it, expect } from "vitest";
import { readFileSync } from "node:fs";
import { resolve } from "node:path";

const css = readFileSync(resolve(__dirname, "../nl/nl.css"), "utf8");
const page = readFileSync(resolve(__dirname, "../agents/agents.css"), "utf8");
const rule = (selector: string, css: string) => {
  const m = css.match(new RegExp(`${selector.replace(/[.>]/g, "\\$&")}\\s*\\{([^}]*)\\}`));
  expect(m, `rule ${selector}`).not.toBeNull();
  return m![1];
};

describe("the Ask your data page's layout", () => {
  it("scrolls as one page", () => {
    expect(rule(".agent-view", page)).toMatch(/overflow(-y)?:\s*auto/);
  });

  it("has no grid of panels side by side", () => {
    expect(css).not.toContain("nl-branches");
    expect(css).not.toMatch(/repeat\(\d/);
  });

  it("gives the queries card the height of what it holds, on a page that scrolls", () => {
    // The shared panel's body fills a fixed height (flex-basis 0), which here is none at all.
    expect(css).toMatch(
      /\.nl-queries > \.result-panel,\s*\.nl-queries \.result-panel__body \{\s*flex: none;/,
    );
  });

  it("scrolls a long result inside its card", () => {
    expect(rule(".nl-scroll", css)).toMatch(/max-height/);
    expect(rule(".nl-scroll", css)).toMatch(/overflow:\s*auto/);
  });
});
