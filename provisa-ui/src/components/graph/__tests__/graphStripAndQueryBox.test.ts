// Copyright (c) 2026 Kenneth Stott
// Canary: 54dabd3b-6da8-49e7-8824-f36a209348ab
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// The Cypher and SPARQL page's strip of icon tabs is as wide as its tabs and stands against the
// left menu, and a query input's border and its hover bar keep one inset. jsdom lays nothing out,
// so the widths are read from the stylesheet.

import { describe, it, expect } from "vitest";
import { readFileSync } from "node:fs";
import { resolve } from "node:path";

const sheet = readFileSync(resolve(__dirname, "../../../pages/GraphPage.css"), "utf8");
const rule = (selector: string) => {
  const at = sheet.indexOf(`\n${selector} {`);
  expect(at, selector).toBeGreaterThanOrEqual(0);
  return sheet.slice(at, sheet.indexOf("}", at));
};

describe("the graph page's strip of icon tabs", () => {
  it("is 32px wide, its line included, round 26px tabs", () => {
    expect(rule(".graph-sidebar-tabs")).toMatch(/\bbox-sizing: border-box;/);
    expect(rule(".graph-sidebar-tabs")).toMatch(/\bwidth: 32px;/);
    expect(rule(".graph-sidebar-tab")).toMatch(/\bwidth: 26px;\s*height: 26px;/);
  });

  it("has no gutter beside the left menu, and the page keeps its other three", () => {
    const page = rule(".explore-shell.graph-page");
    expect(page).toMatch(/padding-inline-start: 0;/);
    expect(page.match(/padding/g)).toHaveLength(1);
  });

  it("keeps the focus ring inside the tab, where the sidebar's edge does not cut it", () => {
    expect(rule(".graph-sidebar-tab:focus-visible")).toMatch(/outline-offset: -2px;/);
  });
});

describe("a query input", () => {
  it("is one line high round its hover bar, and leaves the bar's room at the text's end", () => {
    expect(rule(".gf-query-box")).toContain("min-height: calc(var(--hover-bar-line) + 2px)");
    expect(rule(".gf-query-box .cm-scroller")).toContain(
      "padding-inline: var(--query-box-pad) var(--query-box-bar)",
    );
    expect(rule(".gf-header-query-collapsed")).toContain(
      "padding-inline: var(--query-box-pad) var(--query-box-bar)",
    );
  });

  it("stands off the query bar by the inset its hover bar keeps from it", () => {
    expect(rule(".graph-query-editor-wrap")).toContain("margin: var(--hover-bar-inset)");
  });
});

describe("a favorite's row", () => {
  it("gives the name the whole width, in the text font", () => {
    const label = rule(".graph-fav-label");
    expect(label).toMatch(/flex: 1;\s*min-width: 0;/);
    expect(label).not.toMatch(/font-family/);
  });
});
