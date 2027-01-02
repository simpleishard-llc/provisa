// Copyright (c) 2026 Kenneth Stott
// Canary: 7d3f1c58-2a94-4e6b-b0c7-5e81a9f2d436
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// A term's graph opened on species at one hop offered in its Focus filter only the terms and
// products of species' own neighbourhood: a term the role may read beyond it (clinic) could never be
// focused (maintainer, 2026-12-04). The Focus filter offers every term and product the role may
// read, within the navbar's domains (REQ-2376: a catalog listing is a wildcard), and a term chosen
// from beyond the neighbourhood is focused too, its neighbourhood read.

import { beforeEach, describe, expect, it, vi } from "vitest";
import { fireEvent, render, screen, waitFor } from "../../../test-utils/render";
import "../../../i18n";
import { namedTerms, reader, server, world, type World } from "./termServer";

vi.mock("../graphScene", () => ({
  GraphScene: class {
    constructor() {
      for (const m of [
        "setTheme",
        "setRotate",
        "setGrid",
        "dispose",
        "resetView",
        "setHover",
        "setData",
        "setSelected",
        "focus",
        "setFlat",
        "setArcs",
        "watchView",
        "readerView",
        "showView",
      ])
        (this as Record<string, unknown>)[m] = vi.fn();
    }
  },
}));
vi.mock("../../../context/AuthContext", () => ({ useAuth: () => ({ actingRoles: "analyst" }) }));
const view = vi.hoisted(() => ({ domains: null as ReadonlySet<string> | null }));
vi.mock("../../../lib/viewDomains", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../../../lib/viewDomains")>()),
  useViewDomains: () => view.domains,
}));
const wire = vi.hoisted(() => ({
  read: null as null | ((q: string) => Promise<unknown>),
  sent: [] as string[],
}));
vi.mock("../../../api/metaGraph", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../../../api/metaGraph")>()),
  metaReader: async () => reader(),
  dataGraphql: async (q: string) => {
    wire.sent.push(q);
    return wire.read!(q);
  },
}));
vi.mock("../../../api/lineage", () => ({
  fetchProductLineage: async () => ({ nodes: [], edges: [] }),
}));

import { OntologyModal } from "../OntologyGraph";
import { setStored } from "../../../lib/browserStorage";
import { WHOLE, termGraph, termPreset } from "../ontologyPresets";

// species and breed are the shelter's columns' terms, breed KIND_OF species; clinic, a term of the
// vet product's table, has no link to either: one hop from species never reaches it.
const WORLD: World = world({
  products: [
    { id: "p1", name: "shelter" },
    { id: "p2", name: "vet" },
  ],
  tables: [
    { id: 101, name: "animal", product: "p1", columns: ["species", "breed"] },
    { id: 102, name: "visit", product: "p2", columns: ["clinic"] },
  ],
  terms: [
    { id: 14, name: "species", columns: [[101, "species"]] },
    { id: 16, name: "breed", columns: [[101, "breed"]] },
    { id: 18, name: "clinic", columns: [[102, "clinic"]] },
  ],
  links: [[16, 14, "KIND_OF"]],
});

beforeEach(() => {
  window.localStorage.clear();
  // A reader who chose 3D for this graph, where its Focus filter is (a term's graph opens in 2D,
  // as its inline graph does: maintainer 2026-12-21). The modal here keeps the whole ontology's.
  setStored("graph3d.ontology.org", JSON.stringify({ flat: false }));
  wire.sent.length = 0;
  view.domains = null;
  wire.read = server(WORLD).read;
});

const openSpecies = () =>
  render(
    <OntologyModal
      opened
      onClose={() => {}}
      title="species"
      selected="term:14"
      preset={WHOLE}
      home={termGraph(termPreset(14))}
    />,
  );

describe("a term's graph's Focus filter", () => {
  it("offers a term beyond the neighbourhood drawn, and focuses on it once chosen", async () => {
    openSpecies();
    await screen.findByTestId("graph3d-filter-focus");
    fireEvent.click(screen.getByTestId("graph3d-filter-focus"));
    // clinic is no hop from species, yet the role may read it: it is offered, as is the vet
    // product, and species with it.
    fireEvent.click(await screen.findByTestId("graph3d-filter-focus-option-term:18"));
    expect(screen.getByTestId("graph3d-filter-focus-option-p:p2")).toBeInTheDocument();
    await waitFor(() => expect(screen.getByTestId("graph3d-rest")).toBeChecked());
    // Both are focused, and the query reads from both.
    await waitFor(() =>
      expect(
        wire.sent.some((q) => q.startsWith("query Ontology ") && namedTerms(q).includes(18)),
      ).toBe(true),
    );
    const read = wire.sent.filter((q) => q.startsWith("query Ontology ")).at(-1)!;
    expect(namedTerms(read)).toEqual([14, 18]);
  });

  it("offers only what is in the navbar's domains", async () => {
    view.domains = new Set(["finance"]);
    openSpecies();
    await screen.findByTestId("graph3d-filter-focus");
    // Wait for the catalog's read before judging what is offered.
    await waitFor(() =>
      expect(wire.sent.some((q) => q.startsWith("query FocusCatalog"))).toBe(true),
    );
    fireEvent.click(screen.getByTestId("graph3d-filter-focus"));
    // species is the graph's own (read for it); clinic, in sales alone, is not offered.
    await screen.findByTestId("graph3d-filter-focus-option-term:14");
    expect(screen.queryByTestId("graph3d-filter-focus-option-term:18")).not.toBeInTheDocument();
    expect(screen.queryByTestId("graph3d-filter-focus-option-p:p2")).not.toBeInTheDocument();
  });
});
