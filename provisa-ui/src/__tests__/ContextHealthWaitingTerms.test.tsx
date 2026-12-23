// Copyright (c) 2026 SimpleIsHard LLC
// Canary: 6281069c-9e30-409a-bccb-dbc6b44ae6f4
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2281 rules 7 and 8 (maintainer 2026-12-22): the Suspicious relationships card names what a
// waiting relationship waits on -- each relationship the viewer reads, listed under the row with
// the draft class terms of its tables, each term linked to its glossary entry.

import { describe, expect, it, vi } from "vitest";
import { render, screen } from "../test-utils/render";

vi.mock("../context/AuthContext", () => ({
  useAuth: () => ({ capabilities: ["glossary_read", "table_registration"] }),
}));
vi.mock("../context/DomainFilterContext", async () => ({
  useDomainFilter: (await import("../test-utils/navDomains")).useNavDomainFilter,
}));
vi.mock("../api/contextViews", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../api/contextViews")>()),
  fetchSuspiciousRelationships: vi.fn().mockResolvedValue({
    suspicious: [],
    unread: 0,
    scheduled: null,
  }),
  fetchRelationshipConsistency: vi.fn().mockResolvedValue({
    uncovered: { count: 0, pairs: [] },
    unstated: [],
    no_entity_edges: [],
    waiting: {
      count: 3,
      relationships: [
        {
          id: "order-shipment",
          terms: [
            { id: 6, name: "Shipment" },
            { id: 8, name: "Carrier" },
          ],
        },
        { id: "order-hidden", terms: [] },
      ],
    },
    proposed: [],
    keyed: [],
  }),
}));

import { SuspiciousRelationshipsCard } from "../pages/context/ContextHealthCards";

describe("relationships whose tables' terms are still drafts", () => {
  it("says what they wait on and lists each with its draft terms linked", async () => {
    render(<SuspiciousRelationshipsCard />);
    const label = await screen.findByTestId("health-consistency-waiting-label");
    expect(label).toHaveTextContent("Table relationships whose tables' terms are still drafts");
    expect(screen.getByTestId("health-consistency-waiting")).toHaveTextContent("3");
    const row = screen.getByTestId("health-consistency-waiting-order-shipment");
    expect(row).toHaveTextContent("order-shipment: Shipment, Carrier");
    for (const [id, name] of [
      [6, "Shipment"],
      [8, "Carrier"],
    ] as const) {
      const term = screen.getByTestId(`health-consistency-waiting-order-shipment-term-${id}`);
      expect(term).toHaveTextContent(name);
      expect(term).toHaveAttribute("href", `/context/ontology?term=${id}`);
    }
    // A relationship whose draft terms the viewer does not read is listed, naming none.
    expect(screen.getByTestId("health-consistency-waiting-order-hidden")).toHaveTextContent(
      /^order-hidden$/,
    );
  });
});
