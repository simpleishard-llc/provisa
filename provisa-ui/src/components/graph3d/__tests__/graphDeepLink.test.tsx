// Copyright (c) 2026 Kenneth Stott
// Canary: eccfddaf-16a4-4df1-a65b-ee772bf4b6c6
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2136 (amended 2026-11-28): every graph view is a deep link. A graph opened, expanded or changed
// says so in the address -- which view, and everything it shows -- so that the same address opens the
// same view for a reader who keeps other settings, and Back returns to the one before. A value the
// graph cannot have is refused by name, the address left as it is. The graphs are real; their read and
// their canvases are stood in for.

import { useEffect, useState } from "react";
import { act, cleanup, fireEvent, screen, waitFor, within } from "@testing-library/react";
import { useLocation, useNavigate } from "react-router-dom";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { render } from "../../../test-utils/render";
import type { GraphData } from "../graphModel";

const DATA = vi.hoisted((): GraphData => ({
  nodes: [
    { id: "p:c360", type: "product", label: "customer_360", domains: ["sales"] },
    { id: "term:14", type: "term", label: "Customer", domains: ["sales"], status: "approved" },
    { id: "term:15", type: "term", label: "Party", domains: ["hr"], status: "draft" },
    { id: "term:16", type: "term", label: "Person", domains: ["hr"], status: "approved" },
    { id: "t:1", type: "table", label: "customers", tags: ["gold"], sensitivities: ["pii"] },
    { id: "t:2", type: "table", label: "orders", tags: ["silver"], sensitivities: ["secret"] },
    { id: "t:3", type: "table", label: "by_day", view: "sales.by_day", parameterized: true },
    { id: "c:1", type: "column", label: "id", parent: "t:1" },
    { id: "c:2", type: "column", label: "day", parent: "t:3" },
  ],
  edges: [
    { id: "e1", a: "term:14", b: "term:15", kind: "term_edge", label: "KIND_OF" },
    { id: "e2", a: "term:15", b: "term:16", kind: "term_edge", label: "PART_OF" },
    { id: "e3", a: "term:14", b: "c:1", kind: "term_binding" },
    { id: "e4", a: "t:1", b: "c:1", kind: "has_column" },
    { id: "e8", a: "term:14", b: "c:2", kind: "term_binding" },
    { id: "e9", a: "t:3", b: "c:2", kind: "has_column" },
    { id: "e5", a: "p:c360", b: "t:1", kind: "member" },
    { id: "e6", a: "p:c360", b: "t:2", kind: "member" },
    { id: "e7", a: "p:c360", b: "t:3", kind: "member" },
  ],
}));
const nav = vi.hoisted(() => ({
  domains: ["sales", "hr", "meta"],
  checkedDomains: new Set(["sales", "hr"]),
  domainsEnabled: true,
  domainsPending: false,
  selectDomains: vi.fn(),
  setDomainMenuOpen: () => {},
}));
vi.mock("../../../context/AuthContext", () => ({ useAuth: () => ({ actingRoles: "analyst" }) }));
vi.mock("../../../context/DomainFilterContext", () => ({ useDomainFilter: () => nav }));
vi.mock("../GraphStage", () => ({ GraphStage: () => <div data-testid="scene" /> }));
vi.mock("../LaneStage", () => ({ LaneStage: () => <div data-testid="lanes" /> }));
vi.mock("../useOntology", () => ({
  useOntology: () => ({
    read: { all: DATA, error: null, done: true },
    drawn: DATA,
    query: () => ({ all: DATA, onScope: () => undefined, text: null, language: null }),
  }),
}));
vi.mock("../useFocusCatalog", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../useFocusCatalog")>()),
  useFocusCatalog: () => ({ options: [], error: null }),
}));

import { GraphFavorite } from "../GraphFavorite";
import { OntologySnippet, OntologyView, ProductMapButton } from "../OntologyGraph";
import { expandedGraph } from "../expandedGraph";
import { productPreset, termPreset } from "../ontologyPresets";
import {
  ONTOLOGY_SETTINGS,
  savedGraphSettings,
  writeGraphSettings,
} from "../../../pages/tables/profile3d/graphSettings";

const TERM_KEY = expandedGraph(termPreset(14), null).settingsKey;
const PRODUCT_KEY = expandedGraph(productPreset("c360"), null).settingsKey;

const at: { search: string; go: (steps: number) => void } = { search: "", go: () => {} };
function Address() {
  const navigate = useNavigate();
  const { search } = useLocation();
  useEffect(() => {
    at.search = decodeURIComponent(search);
    at.go = (steps) => act(() => void navigate(steps));
  }, [search, navigate]);
  return null;
}

/** A page of graphs: a term's and a product's snippets, the Product map's button, the dialogs. */
const page = (search: string) =>
  render(
    <>
      <OntologySnippet preset={termPreset(14)} name="Customer" testId="term" />
      <OntologySnippet preset={productPreset("c360")} name="customer_360" testId="product" />
      <ProductMapButton />
      <GraphFavorite />
      <Address />
    </>,
    { initialEntries: [`/data-products${search}`] },
  );

function OntologyPage({ kept }: { kept: string }) {
  const [search, setSearch] = useState(kept);
  return (
    <>
      <input data-testid="search" value={search} onChange={(e) => setSearch(e.target.value)} />
      <OntologyView search={search} onSearch={setSearch} />
      <GraphFavorite onOntology={() => {}} />
      <Address />
    </>
  );
}
const ontology = (search: string, kept = "") =>
  render(<OntologyPage kept={kept} />, { initialEntries: [`/context/ontology${search}`] });

const radio = (name: string, id = "graph3d") =>
  within(screen.getByTestId(id)).getByRole("radio", { name });
const choose = async (menu: string, value: string) => {
  fireEvent.click(screen.getByTestId(`graph3d-${menu}`));
  fireEvent.click(await screen.findByTestId(`graph3d-${menu}-option-${value}`));
  fireEvent.click(screen.getByTestId(`graph3d-${menu}`));
};
const says = (...parts: string[]) =>
  waitFor(() => {
    const named = at.search.slice(1).split("&");
    for (const part of parts) expect(named).toContain(part);
  });

vi.stubGlobal(
  "IntersectionObserver",
  class {
    private cb: IntersectionObserverCallback;
    constructor(cb: IntersectionObserverCallback) {
      this.cb = cb;
    }
    observe() {
      this.cb(
        [{ isIntersecting: true } as IntersectionObserverEntry],
        this as unknown as IntersectionObserver,
      );
    }
    unobserve() {}
    disconnect() {}
  },
);

beforeEach(() => {
  window.localStorage.clear();
  nav.checkedDomains = new Set(["sales", "hr"]);
  nav.selectDomains.mockClear();
});

describe("a graph opened in its dialog", () => {
  it.each([
    ["term", "term-expand", "graph=term:14", "Customer: graph", ["g.view=2d", "g.hops=1"]],
    ["product", "product-expand", "graph=p:c360", "customer_360: graph", ["g.view=3d"]],
    ["map", "product-map-open", "graph=product-map", "Product map", ["g.view=3d"]],
  ])("%s: is named in the address with what it shows", async (_, button, named, title, state) => {
    page("?product=c360");
    fireEvent.click(await screen.findByTestId(button));
    expect(await screen.findByRole("heading", { name: title })).toBeInTheDocument();
    await says("product=c360", named, "g.preset=ontology", "g.layout=auto", ...state);
    // Opening it is one step: Back closes it.
    at.go(-1);
    await waitFor(() => expect(screen.queryByTestId("graph3d-dimension")).toBeNull());
    expect(at.search).toBe("?product=c360");
    at.go(1);
    expect(await screen.findByTestId("graph3d-dimension")).toBeInTheDocument();
  });

  it("closed, is out of the address, which Back returns to", async () => {
    page("?product=c360&graph=p:c360");
    fireEvent.click(radio("2D"));
    await says("g.view=2d");
    const open = at.search;
    fireEvent.keyDown(screen.getByTestId("graph3d-dimension"), { key: "Escape" });
    await waitFor(() => expect(at.search).toBe("?product=c360"));
    at.go(-1);
    await waitFor(() => expect(at.search).toBe(open));
    await waitFor(() => expect(radio("2D")).toBeChecked());
  });
});

describe("what a graph shows", () => {
  it("is all in its address, which opens it the same for one who keeps other settings", async () => {
    page("?graph=term:14");
    fireEvent.click(await screen.findByTestId("graph3d-include-parameterized"));
    fireEvent.click(screen.getByTestId("graph3d-include-views"));
    fireEvent.click(screen.getByRole("radio", { name: "Taxonomy" }));
    fireEvent.click(radio("3D"));
    fireEvent.click(radio("3"));
    fireEvent.click(radio("Force"));
    fireEvent.click(screen.getByTestId("graph3d-lateral"));
    await choose("layers-menu", "columns");
    await choose("terms-menu", "draft");
    await choose("terms-menu", "unconnected");
    await choose("filter-domain", "hr");
    await choose("filter-edge-type", "PART_OF");
    await choose("filter-tag", "gold");
    await choose("filter-sensitivity", "pii");
    await choose("filter-focus", "term:16");
    await says(
      "graph=term:14",
      "g.preset=taxonomy",
      "g.view=3d",
      "g.hops=3",
      "g.layout=force",
      "g.associations=off",
      "g.views=on",
      "g.parameterized=on",
      "g.unconnected=off",
      "g.domains=sales",
      "g.tags=gold",
      "g.sensitivity=pii",
      "g.focus=term:14",
      "g.focus=term:16",
      "g.every=ticked",
    );
    expect(at.search).toContain("g.hidden=draft");
    const link = at.search;
    const shown = savedGraphSettings(TERM_KEY);

    // Another reader, whose own settings for the graph are all others.
    cleanup();
    window.localStorage.clear();
    const own = { preset: "ontology", flat: true, depth: "1", layout: "layered", tags: ["silver"] };
    writeGraphSettings(TERM_KEY, own);
    page(link);
    await waitFor(() => expect(radio("Taxonomy")).toBeChecked());
    for (const on of ["3D", "3", "Force"]) expect(radio(on)).toBeChecked();
    expect(screen.getByTestId("graph3d-rest")).toBeChecked();
    expect(savedGraphSettings(TERM_KEY)).toMatchObject(shown);
    expect(at.search).toBe(link);
    // The link decides the visit; what they keep is as it was.
    fireEvent.keyDown(screen.getByTestId("graph3d-dimension"), { key: "Escape" });
    await waitFor(() => expect(screen.queryByTestId("graph3d-dimension")).toBeNull());
    expect(savedGraphSettings(TERM_KEY)).toEqual(own);
  });

  it("is what the reader keeps where the address does not say", async () => {
    writeGraphSettings(PRODUCT_KEY, { flat: true, depth: "4" });
    page("?graph=p:c360");
    await says("g.view=2d", "g.hops=4", "g.focus=p:c360", "g.every=domains", "g.every=edges");
  });

  it("with the rest of the model is focused on nothing, and stays so reloaded", async () => {
    page("?graph=p:c360");
    fireEvent.click(await screen.findByTestId("graph3d-rest"));
    await says("g.focus=");
    const link = at.search;
    cleanup();
    page(link);
    await waitFor(() => expect(screen.getByTestId("graph3d-rest")).toBeChecked());
    expect(at.search).toBe(link);
  });

  it("is a step for each choice, which Back and Forward go through", async () => {
    page("?graph=p:c360");
    await says("g.view=3d");
    fireEvent.click(radio("Taxonomy"));
    await says("g.preset=taxonomy");
    fireEvent.click(radio("3"));
    await says("g.hops=3");
    at.go(-1);
    await says("g.preset=taxonomy", "g.hops=1");
    await waitFor(() => expect(radio("1")).toBeChecked());
    expect(radio("Taxonomy")).toBeChecked();
    at.go(-1);
    await waitFor(() => expect(radio("Ontology")).toBeChecked());
    await says("g.preset=ontology");
    at.go(2);
    await waitFor(() => expect(radio("3")).toBeChecked());
    expect(radio("Taxonomy")).toBeChecked();
    await says("g.preset=taxonomy", "g.hops=3");
  });

  it("names the navbar's domains, and a link puts them back", async () => {
    nav.checkedDomains = new Set(["hr"]);
    page("?graph=p:c360");
    await says("g.ticked=hr");
    cleanup();
    nav.checkedDomains = new Set(["sales", "hr"]);
    page("?graph=p:c360&g.ticked=hr");
    await waitFor(() => expect(nav.selectDomains).toHaveBeenCalledWith(["hr"]));
  });
});

describe("the Ontology page's graph", () => {
  it("is the page's address, with its search, and its dialog's", async () => {
    ontology("?panel=graph");
    await says("panel=graph", "g.view=3d");
    fireEvent.change(screen.getByTestId("search"), { target: { value: "customer" } });
    fireEvent.click(radio("2D", "ontology"));
    await says("search=customer", "g.view=2d");
    fireEvent.click(screen.getByTestId("ontology-expand"));
    await says("panel=graph", "graph=ontology", "g.view=2d");
    await screen.findByTestId("graph3d-dimension");
    fireEvent.click(radio("3D"));
    await says("graph=ontology", "g.view=3d");
    fireEvent.keyDown(screen.getByTestId("graph3d-dimension"), { key: "Escape" });
    await waitFor(() => expect(at.search).not.toContain("graph=ontology"));
    await says("panel=graph", "g.view=3d", "search=customer");
  });

  it("opens as the link says, search included, whatever the reader keeps", async () => {
    writeGraphSettings(ONTOLOGY_SETTINGS, { flat: false });
    ontology("?panel=graph&g.view=2d", "party");
    await waitFor(() => expect(radio("2D", "ontology")).toBeChecked());
    expect(screen.getByTestId("search")).toHaveValue("");
    cleanup();
    ontology("?graph=ontology&g.view=2d&search=customer", "party");
    await waitFor(() => expect(radio("2D")).toBeChecked());
    expect(screen.getByTestId("search")).toHaveValue("customer");
    // Closed from there, the page's graph is the one the link opened, not the reader's own.
    fireEvent.keyDown(screen.getByTestId("graph3d-dimension"), { key: "Escape" });
    await waitFor(() => expect(screen.queryByTestId("graph3d-dimension")).toBeNull());
    await waitFor(() => expect(radio("2D", "ontology")).toBeChecked());
  });

  it("follows settings set from outside it (Polly) under a link", async () => {
    ontology("?panel=graph&g.view=2d");
    await waitFor(() => expect(radio("2D", "ontology")).toBeChecked());
    act(() => writeGraphSettings(ONTOLOGY_SETTINGS, { flat: false, preset: "taxonomy" }));
    await waitFor(() => expect(radio("3D", "ontology")).toBeChecked());
    await says("g.view=3d", "g.preset=taxonomy");
  });
});

describe("a wrong value in the address", () => {
  it.each([
    ["g.preset=tree", "g.preset", "tree"],
    ["g.view=4d", "g.view", "4d"],
    ["g.hops=7", "g.hops", "7"],
    ["g.hops=2&g.hops=3", "g.hops", "3"],
    ["g.layout=radial", "g.layout", "radial"],
    ["g.layers=clouds", "g.layers", "clouds"],
    ["g.hidden=lost", "g.hidden", "lost"],
    ["g.attraction=9", "g.attraction", "9"],
    ["g.grid=maybe", "g.grid", "maybe"],
    ["g.zoom=2", "g.zoom", "2"],
    ["g.every=tags", "g.every", "tags"],
    ["g.domains=hr&g.every=domains", "g.every", "domains"],
    ["g.focus=table:1", "g.focus", "table:1"],
    ["g.ticked=legal", "g.ticked", "legal"],
    ["g.domains=legal", "g.domains", "legal"],
    ["g.edges=EATS", "g.edges", "EATS"],
    ["g.tags=bronze", "g.tags", "bronze"],
    ["g.sensitivity=loud", "g.sensitivity", "loud"],
    ["g.focus=term:99", "g.focus", "term:99"],
  ])("%s: is refused by name, nothing drawn, the address left", async (state, param, value) => {
    const link = `?graph=p:c360&${state}`;
    page(link);
    const said = await screen.findByTestId("graph3d-link-refused");
    expect(said).toHaveTextContent(`${param} cannot be “${value}” in this graph.`);
    const dialog = screen.getByTestId("graph3d-modal");
    expect(within(dialog).queryByTestId("scene")).toBeNull();
    expect(within(dialog).queryByTestId("lanes")).toBeNull();
    // Nor does the panel beside it tell of another graph.
    expect(within(dialog).queryByTestId("graph3d-side-panel")).toBeNull();
    expect(at.search).toBe(link);
  });

  it.each(["tree", "term:abc", "ontology"])("graph=%s: no graph of the page", async (named) => {
    page(`?graph=${named}`);
    expect(await screen.findByTestId("graph-link-refused")).toHaveTextContent(
      `graph cannot be “${named}”`,
    );
  });

  it("Layered is refused where the graph's links close a cycle", async () => {
    DATA.edges.push({
      id: "back",
      a: "term:15",
      b: "term:14",
      kind: "term_edge",
      label: "KIND_OF",
    });
    try {
      const link = "?graph=p:c360&g.view=3d&g.hops=all&g.layout=layered";
      page(link);
      expect(await screen.findByTestId("graph3d-link-refused")).toHaveTextContent(
        "g.layout cannot be “layered”",
      );
      expect(at.search).toBe(link);
    } finally {
      DATA.edges.pop();
    }
  });

  it("a term that is not there is refused by its name", async () => {
    page("?graph=term:99");
    expect(await screen.findByTestId("graph3d-link-refused")).toHaveTextContent(
      "graph cannot be “term:99”",
    );
  });

  it("is refused on the Ontology page's own graph", async () => {
    ontology("?panel=graph&g.view=4d");
    expect(await screen.findByTestId("ontology-link-refused")).toHaveTextContent("4d");
    expect(at.search).toBe("?panel=graph&g.view=4d");
  });

  it("chosen again on the graph, the graph is drawn and named as it is", async () => {
    page("?graph=p:c360&g.domains=legal");
    await screen.findByTestId("graph3d-link-refused");
    await choose("filter-domain", "hr");
    await waitFor(() => expect(screen.queryByTestId("graph3d-link-refused")).toBeNull());
    await says("g.domains=hr");
    expect(at.search).not.toContain("legal");
  });

  it("remembered, a choice the graph has lost is only dropped", async () => {
    writeGraphSettings(PRODUCT_KEY, { domains: ["hr", "gone"] });
    page("?graph=p:c360");
    await says("g.domains=hr");
    expect(screen.queryByTestId("graph3d-link-refused")).toBeNull();
    expect(at.search).not.toContain("gone");
  });
});
