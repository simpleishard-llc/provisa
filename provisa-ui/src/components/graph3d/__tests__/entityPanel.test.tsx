// Copyright (c) 2026 Kenneth Stott
// Canary: 7d463a50-95a0-42c3-9582-a30f207a4d33
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2459 (amended 2026-12-24): the detail panel of the entity map and of the ontology graph lists an
// entity's columns in two groups, its sources by their role and what refers to it, never IS; and no
// link it draws leads to the address already shown -- on the map the entity's own row leads to the
// entity's panel, on the ontology graph to the map.

import { beforeEach, describe, expect, it, vi } from "vitest";
import { useLocation } from "react-router-dom";
import { fireEvent, render, screen, waitFor, within } from "../../../test-utils/render";
import { ENTITIES, PETS, PET_PRODUCT } from "./petEntityFixture";

const api = vi.hoisted(() => ({ fetchEntities: vi.fn() }));
vi.mock("../../../api/entities", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../../../api/entities")>()),
  ...api,
}));
vi.mock("../LaneStage", () => ({ LaneStage: () => <div data-testid="x-lanes" /> }));

import { GraphExplorer } from "../GraphExplorer";
import { ONTOLOGY_SCOPE, PRODUCT_MAP_SCOPE, type GraphNode } from "../graphModel";
import { entityMapHref, erdHref, lineageHref, nodeHref } from "../nodeHref";
import { snippetLayers } from "../ontologyPresets";
import { entityHref } from "../../../lib/entityHref";

const Address = () => {
  const { pathname, search } = useLocation();
  return <output data-testid="address">{pathname + search}</output>;
};

/** The graph drawn: the entity map, the Ontology page's, or a product's by the Product map's rules. */
type Drawn = "map" | "ontology" | "product";
const open = async (drawn: Drawn, selected: string, address: string, focus = "term:1") => {
  const map = drawn === "map";
  const product = drawn === "product";
  const view = render(
    <>
      <Address />
      <GraphExplorer
        data={product ? PET_PRODUCT : PETS}
        scope={product ? PRODUCT_MAP_SCOPE : ONTOLOGY_SCOPE}
        layers={product ? snippetLayers({ products: true }) : undefined}
        preset="ontology"
        focus={focus}
        selected={selected}
        depth={2}
        settingsKey={{ kind: map ? "map" : "ontology", subject: null }}
        exportName="x"
        entityMap={map ? [] : null}
        opensFlat
        testId="x"
      />
    </>,
    { initialEntries: [address] },
  );
  await screen.findByTestId("x-lanes");
  await screen.findByTestId("x-detail");
  return view;
};

const rows = (group: string) =>
  [...screen.getByTestId(`x-group-${group}`).querySelectorAll(".p3d-row")].map((r) =>
    r.textContent?.replace(/\u00a0|\u200b/g, " ").trim(),
  );

beforeEach(() => {
  window.localStorage.clear();
  api.fetchEntities.mockReset().mockResolvedValue({ can_create: false, entities: ENTITIES });
});

describe.each([
  ["the entity map", "map" as const, "/context/entities?tab=map&focus=pet"],
  ["the ontology graph", "ontology" as const, "/context/ontology"],
])("%s's panel", (_name, drawn, address) => {
  it("lists an entity's sources by role, then what refers to it, never IS", async () => {
    await open(drawn, "term:1", address);
    await waitFor(() => expect(screen.getByTestId("x-group-sources")).toBeInTheDocument());
    expect(rows("sources").sort()).toEqual([
      "→ breedAttribute",
      "→ microchipIdentifier",
      "→ nameName",
    ]);
    expect(rows("references").sort()).toEqual(["→ mother_idREFERS TO", "→ pet_idREFERS TO"]);
    expect(screen.getByTestId("x-group-sources")).toHaveTextContent("Sources");
    expect(screen.getByTestId("x-group-references")).toHaveTextContent("Refers to this entity");
    expect(within(screen.getByTestId("x-detail")).queryByText("IS")).toBeNull();
  });

  it("says the same of a column picked itself", async () => {
    await open(drawn, "c:20:pet_id", address);
    expect(await screen.findByText("REFERS TO")).toBeInTheDocument();
    expect(within(screen.getByTestId("x-detail")).queryByText("IS")).toBeNull();
  });

  it("says why the tables are not told apart when the sources cannot be read", async () => {
    api.fetchEntities.mockRejectedValue(new Error("No access to domain"));
    await open(drawn, "term:1", address);
    expect(await screen.findByTestId("x-sources-note")).toHaveTextContent("No access to domain");
    expect(screen.queryByTestId("x-group-references")).toBeNull();
  });
});

it("says why when a table may be a source the reader is not shown, and calls it no reference", async () => {
  api.fetchEntities.mockResolvedValue({
    can_create: false,
    entities: ENTITIES.map((e) => ({ ...e, hidden_sources: 1 })),
  });
  await open("map", "term:1", "/context/entities?tab=map&focus=pet");
  expect(await screen.findByTestId("x-sources-note")).toHaveTextContent("cannot read");
  expect(screen.getByTestId("x-group-sources")).toBeInTheDocument();
  expect(screen.queryByTestId("x-group-references")).toBeNull();
});

const byId = (id: string) => PETS.nodes.find((n) => n.id === id) as GraphNode;
const hrefOf = (id: string) => nodeHref(byId(id));
const canonical = (href: string) => {
  const at = new URL(href, "http://x");
  at.searchParams.sort();
  return `${at.pathname}?${at.searchParams}`;
};

/** Where the panel's links lead with ``id`` picked at the address ``at``. */
const linksAt = async (drawn: Drawn, id: string, at: string) => {
  // A second entity is drawn where it is focused; everything else, where the pet or product is.
  const focus = drawn === "product" ? "p:9" : id === "term:2" ? id : "term:1";
  const view = await open(drawn, id, at, focus);
  await waitFor(() => expect(api.fetchEntities).toHaveBeenCalled());
  const hrefs = [...screen.getByTestId("x-detail").querySelectorAll("a[href]")].map((a) =>
    canonical(a.getAttribute("href") as string),
  );
  view.unmount();
  return hrefs;
};

const PICKED = ["term:1", "term:2", "term:3", "t:10", "t:20", "c:10:microchip", "c:20:pet_id"];
const PANELS: [Drawn, string][] = [
  ...PICKED.map((id): [Drawn, string] => ["ontology", id]),
  ["product", "p:9"],
  ["product", "t:10"],
  ["product", "t:20"],
];

describe("the panel's links", () => {
  it.each(PICKED)("of %s never lead to the map from the map", async (id) => {
    for (const at of [
      "/context/entities?tab=map",
      "/context/entities?tab=map&focus=pet",
      "/context/entities?tab=map&focus=pet&of=pet",
    ]) {
      const links = await linksAt("map", id, at);
      expect(links.length).toBeGreaterThan(0);
      for (const href of links) expect(href).not.toContain("tab=map");
    }
  });

  // The graph is drawn over its own page and expanded over a term's, a table's or a product's: the
  // panel is opened at each address any of its links leads to, and none of them leads there.
  it.each(PANELS)("in the %s graph of %s never lead to the page shown", async (drawn, id) => {
    const links = new Set(await linksAt(drawn, id, "/context/ontology"));
    expect(links.size).toBeGreaterThan(0);
    for (const at of links) {
      const there = new Set(await linksAt(drawn, id, at));
      expect(there).toEqual(new Set([...links].filter((l) => l !== at)));
    }
  });

  it("are every kind the panel can draw", async () => {
    const all = new Set<string>();
    for (const [drawn, id] of PANELS)
      for (const href of await linksAt(drawn, id, "/context/ontology")) all.add(href);
    const kinds = {
      term: hrefOf("term:3"),
      column: hrefOf("c:20:pet_id"),
      table: hrefOf("t:20"),
      product: entityHref("product", "9"),
      domain: entityHref("domain", "pets"),
      source: entityHref("source", "petstore"),
      map: entityMapHref("pet"),
      erd: erdHref(byId("t:20")),
      lineage: lineageHref("pet_store.pets"),
    };
    for (const [kind, href] of Object.entries(kinds))
      expect(all.has(canonical(href)), kind).toBe(true);
  });

  it("open the entity's own panel from the map", async () => {
    await open("map", "term:1", "/context/entities?tab=map&focus=pet&of=pet");
    fireEvent.click(screen.getByTestId("x-facts-entity"));
    expect(screen.getByTestId("address")).toHaveTextContent("/context/entities?entity=pet");
  });

  it("open the map on the entity from the ontology graph", async () => {
    await open("ontology", "term:1", "/context/ontology");
    fireEvent.click(screen.getByTestId("x-facts-entity"));
    expect(screen.getByTestId("address")).toHaveTextContent("/context/entities?tab=map&focus=pet");
  });
});
