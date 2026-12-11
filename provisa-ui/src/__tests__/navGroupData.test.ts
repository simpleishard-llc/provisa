// Copyright (c) 2026 Kenneth Stott
// Canary: 6cfbdc69-9807-48bb-9944-2820544c275e
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2259 (amended 2026-12-05, FIVE COMPONENTS IN THE TOP BAR): Data is one navigation group like
// Context, its pages as sub-tabs in this order: Sources, Tables, Relationships, Views, Metrics,
// Commands, Lineage. Derived is no longer a group; its pages are lifted into Data. Page addresses
// do not change.

import { beforeEach, describe, it, expect } from "vitest";
import i18n from "../i18n";
import { NAV_BAR, NAV_GROUPS, landingPath, writeLastSubnav } from "../components/navGroups";

const data = () => NAV_GROUPS.find((g) => g.id === "data")!;

describe("the Data nav group", () => {
  beforeEach(() => localStorage.clear());

  it("is labelled Data and holds the data pages in order", () => {
    expect(i18n.t(data().labelKey)).toBe("Data");
    expect(data().items.map((i) => i.to)).toEqual([
      "/sources",
      "/tables",
      "/relationships",
      "/views",
      "/metrics",
      "/commands",
      "/lineage",
    ]);
  });

  it("replaces the Derived group: no group or bar link holds a data page besides it", () => {
    expect(NAV_GROUPS.some((g) => g.id === "model")).toBe(false);
    const pages = data().items.map((i) => i.to);
    for (const g of NAV_GROUPS.filter((x) => x.id !== "data")) {
      expect(
        g.items.filter((i) => pages.includes(i.to)),
        g.id,
      ).toEqual([]);
    }
    expect(NAV_BAR.filter((e) => e.kind === "link" && pages.includes(e.to))).toEqual([]);
  });

  it("keeps the tour's anchors on the Sources, Tables and Relationships sub-tabs", () => {
    expect(
      Object.fromEntries(
        data()
          .items.slice(0, 3)
          .map((i) => [i.to, i.tour]),
      ),
    ).toEqual({
      "/sources": "nav-sources",
      "/tables": "nav-tables",
      "/relationships": "nav-relationships",
    });
  });

  it("opens the app on Sources even when another Data sub-tab is remembered", () => {
    // REQ-1327 (amended 2026-11-29): every role the bar shows Sources to opens on it.
    writeLastSubnav("data", "/lineage");
    expect(landingPath(["source_registration", "view_governance"], false)).toBe("/sources");
  });

  it("does not send a reader to a nav group called Derived or Model", () => {
    expect(i18n.t("lineagePage.emptyBody")).toContain("(Data → Views)");
    expect(i18n.t("lineagePage.emptyBody")).not.toContain("Derived →");
    expect(i18n.t("lineagePage.emptyBody")).not.toContain("Model →");
    expect(i18n.t("pageHelp.purpose.contextMetrics")).toContain("edited under Data");
  });
});
