// Copyright (c) 2026 Kenneth Stott
// Canary: ebbdcd6e-ff5a-468a-9589-f5d2df74f249
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// A data product's panel shows every value of the product under its form's labels, its ID among
// them, an empty one as "—".

import { describe, it, expect, vi } from "vitest";
import { fireEvent, render, screen, within } from "../../../test-utils/render";
import { DataProductDetailPanel } from "../DataProductDetailPanel";
import type { DataProduct } from "../../../types/admin";
import { lifecycleProps } from "./lifecycleProps";

// A name is a link for a viewer who may open its page (EntityLink); this one may open none.
vi.mock("../../../context/AuthContext", () => ({ useAuth: () => ({ capabilities: [] }) }));

// Who an owner role resolves to is its own fetch, held by its own tests.
vi.mock("../../../components/OwnerResolution", () => ({ OwnerResolutionInline: () => null }));
// The panel's 3D graph is its own component, held by its own tests.
vi.mock("../../../components/graph3d/OntologyGraph", () => ({
  OntologySnippet: () => null,
}));

const PRODUCT = {
  id: "pet_health",
  domainId: "pet-store",
  name: "Pet Health",
  version: "1.2.0",
  status: "live",
  owners: ["vera", "vik"],
  namedOwners: [
    { principal: "vera", kind: "person" as const },
    { principal: "vik", kind: "person" as const },
  ],
  teamRole: null,
  support: "#pet-health",
  supportContact: "vets@petstore.example",
  purpose: "Health records of the pets in care",
  limitations: null,
  usage: "Join on pet_id",
  createdAt: "2026-10-01T09:00:00+00:00",
} as unknown as DataProduct;

function fields(p: DataProduct): [string, string][] {
  render(
    <DataProductDetailPanel
      p={p}
      core={{ product: p, queries: { graphql: "", sql: "", jsonapi: "" } }}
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
  // The values are in the header's Details, closed at first.
  fireEvent.click(screen.getByTestId(`data-product-card-details-${p.id}-toggle`));
  return (
    within(screen.getByTestId(`data-product-read-${p.id}`))
      // Opened just now: its open transition has not run in the test's document.
      .getAllByRole("term", { hidden: true })
      .map((dt) => [dt.textContent ?? "", dt.nextElementSibling?.textContent ?? ""])
  );
}

describe("a data product's read view", () => {
  it("shows every value of the product, under the form's labels", () => {
    expect(fields(PRODUCT)).toEqual([
      ["ID", "pet_health"],
      ["Name", "Pet Health"],
      ["Domain", "pet-store"],
      ["Version", "1.2.0"],
      ["Status", "Live"],
      ["Owner", "vera, vik"],
      ["Team", "—"],
      ["Support", "#pet-health"],
      ["Support contact", "vets@petstore.example"],
      ["Purpose", "Health records of the pets in care"],
      ["Limitations", "—"],
      ["Usage", "Join on pet_id"],
      // When it was created, in the reader's language: read-only, it has no form field.
      ["Created", new Date("2026-10-01T09:00:00+00:00").toLocaleString("en")],
    ]);
  });
});
