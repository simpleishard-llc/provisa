// Copyright (c) 2026 Kenneth Stott
// Canary: 225457fc-d564-4c7d-942d-0d7ad3e83316
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// Each Related Tables entry -- its table, its relationship types and paths, what it goes through,
// its description -- shows at most three lines, its ellipsis opening the entry in place and
// closing it again (ClampedDetail). jsdom lays nothing out, so an entry's height is set here.

import { afterEach, describe, expect, it, vi } from "vitest";
import { fireEvent, render, screen } from "../../../test-utils/render";
import { DataProductDetailPanel } from "../DataProductDetailPanel";
import { lifecycleProps } from "./lifecycleProps";
import { openSection } from "./panelSections";
import type { CoreEdge } from "../productCore";
import type { DataProduct } from "../../../types/admin";

// A name is a link for a viewer who may open its page (EntityLink); this one may open none.
vi.mock("../../../context/AuthContext", () => ({ useAuth: () => ({ capabilities: [] }) }));

vi.mock("../../../components/OwnerResolution", () => ({ OwnerResolutionInline: () => null }));
vi.mock("../../../components/graph3d/OntologyGraph", () => ({
  OntologySnippet: () => <div data-testid="graph-panel" />,
}));

const PRODUCT = {
  id: "pet_health",
  domainId: "pet-store",
  name: "Pet Health",
  customProperties: {},
  owners: [],
  namedOwners: [],
} as unknown as DataProduct;

const EDGE: CoreEdge = {
  id: "pet_health:related:12",
  kind: "related",
  targetProductId: null,
  targetTableId: 12,
  direct: false,
  hops: 3,
  pathCount: 2,
  aliases: "HAS_OWNER, VISITED_BY",
  supportingTables: "pet-store.visits, pet-store.appointments, pet-store.clinics",
  targetTable: {
    id: 12,
    domainId: "pet-store",
    tableName: "owners",
    alias: null,
    description: "Everyone who has adopted or fostered a pet, with how to reach them.",
  },
};

function laidOut(lines: number) {
  vi.spyOn(HTMLElement.prototype, "scrollHeight", "get").mockReturnValue(lines * 20);
  vi.spyOn(HTMLElement.prototype, "clientHeight", "get").mockReturnValue(Math.min(lines, 3) * 20);
}

afterEach(() => vi.restoreAllMocks());

function panel() {
  render(
    <DataProductDetailPanel
      p={PRODUCT}
      core={{
        product: PRODUCT,
        edges: [EDGE],
        queries: { graphql: "", sql: "", jsonapi: "" },
      }}
      coreError={null}
      reader={null}
      canEdit={false}
      canDelete={false}
      owner
      seesConsumers
      lineageLoading={false}
      lineageError=""
      lineageGraph={null}
      onEdit={vi.fn()}
      onDelete={vi.fn()}
      {...lifecycleProps()}
    />,
  );
  openSection("related", "pet_health");
}

describe("a Related Tables entry", () => {
  it("is held to three lines, its ellipsis opening the whole entry in place and closing it", () => {
    laidOut(6);
    panel();
    const toggle = screen.getByTestId("data-product-related-pet_health-12");
    const text = screen.getByTestId("data-product-related-pet_health-12-text");
    expect(text).toHaveTextContent("pet-store.owners");
    expect(text).toHaveTextContent("HAS_OWNER, VISITED_BY");
    expect(text).toHaveTextContent("Everyone who has adopted");
    expect(toggle).toHaveAttribute("aria-expanded", "false");
    expect(text).toHaveStyle({ overflow: "hidden" });
    fireEvent.click(toggle);
    expect(toggle).toHaveAttribute("aria-expanded", "true");
    expect(text).not.toHaveStyle({ overflow: "hidden" });
    fireEvent.click(toggle);
    expect(toggle).toHaveAttribute("aria-expanded", "false");
  });

  it("that fits in three lines shows no ellipsis", () => {
    laidOut(2);
    panel();
    expect(screen.queryByTestId("data-product-related-pet_health-12")).toBeNull();
    expect(screen.getByTestId("data-product-related-pet_health-12-text")).toHaveTextContent(
      "pet-store.owners",
    );
  });
});
