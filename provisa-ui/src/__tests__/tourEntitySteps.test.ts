// Copyright (c) 2026 Kenneth Stott
// Canary: 562e00f2-5dd4-4be4-ac06-c1bf0219d56c
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2281: a named demo's entity step opens the entity's panel on the Entities page from its deep
// link, on the tab the step names.
import { describe, it, expect } from "vitest";
import { demoTourSteps } from "../tour/demoTour";

const EXAMPLES = [{ name: "1-billed-by-product", query: "query BilledByProduct { a }" }];

describe("a demo's entity step", () => {
  it("opens an entity's panel on the Entities page, on the tab its step names", () => {
    const [panel, tab] = demoTourSteps(
      [
        { key: "e", route: "/context/entities", capability: "glossary_read", entity: "customer" },
        {
          key: "s",
          route: "/context/entities",
          capability: "glossary_read",
          entity: "customer",
          open: "sources",
        },
      ],
      EXAMPLES,
    );
    expect(panel.route).toBe("/context/entities?entity=customer");
    expect(panel.element).toBe('[data-testid="entity-detail-customer"]');
    expect(panel.waitMs).toBe(60000);
    expect(tab.route).toBe("/context/entities?entity=customer&section=sources");
    expect(tab.element).toBe('[data-testid="entity-detail-customer"]');
  });
});
