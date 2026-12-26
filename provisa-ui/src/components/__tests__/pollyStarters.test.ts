// Copyright (c) 2026 Kenneth Stott
// Canary: 7e4b1c92-3d6f-4a85-b0c7-91f2e8d5a463
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2435: each list page's question names a page the app routes to and a question in the
// catalogs, and the starters never pass six.

import { describe, it, expect } from "vitest";
import i18n from "../../i18n";
import { PAGE_ROUTES } from "./appRoutes";
import { LIST_PAGE_QUESTIONS, MAX_STARTERS, starterKeys } from "../pollyStarters";

const GRID = {
  columns: ["a"],
  types: ["text"],
  rows: 1,
  partial: false,
  sample: null,
  sort: [],
  groupBy: [],
};

describe("pollyStarters (REQ-2435)", () => {
  it("each list page is a page the app routes to", () => {
    const routed = new Set(PAGE_ROUTES.map((r) => r.path));
    expect(Object.keys(LIST_PAGE_QUESTIONS).filter((p) => !routed.has(p))).toEqual([]);
  });

  it("each list page's question is in the English catalog", () => {
    const missing = Object.values(LIST_PAGE_QUESTIONS).filter(
      (k) => !i18n.exists(`chatPanel.listSuggestion.${k}`, { lng: "en" }),
    );
    expect(missing).toEqual([]);
  });

  it("never more than six, even with a grid, an editor and a list question", () => {
    const keys = starterKeys("/sources", {
      editor: { language: "sql", text: "SELECT 1", tab: null },
      results: [GRID],
    });
    expect(keys).toHaveLength(MAX_STARTERS);
    expect(keys.slice(0, 3)).toEqual([
      "chatPanel.screenSuggestion.filterSort",
      "chatPanel.screenSuggestion.explainQuery",
      "chatPanel.listSuggestion.sources",
    ]);
  });
});
