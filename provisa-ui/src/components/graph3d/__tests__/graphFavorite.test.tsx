// Copyright (c) 2026 Kenneth Stott
// Canary: e24fcaff-0582-4d9a-ac12-50b65bd1f776
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2425 (amended 2026-12-25, DIAGRAMS ARE FAVORITES): the star by the 2D/3D switch of every full
// or expanded graph -- the Ontology page's, a term's, a product's, the Product map's -- keeps the
// graph's settings and focus as they stand; a favorite pressed puts them back, over whatever the
// reader set since, and a reload keeps what they set. A snippet has no star. The graphs are real;
// their read and their canvases are stood in for.

import { fireEvent, screen, waitFor } from "@testing-library/react";
import { Link, useLocation } from "react-router-dom";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { render } from "../../../test-utils/render";
import * as favoritesApi from "../../../api/favorites";
import type { GraphDiagramState, OpenedFavorite } from "../../../api/favorites";
import { FACTS } from "./fixture";

vi.mock("../../../api/favorites", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../../../api/favorites")>()),
  createFavorite: vi.fn(),
  fetchFavorites: vi.fn(async () => ({ favorites: [] as unknown[] })),
  fetchFavorite: vi.fn(),
}));
const createFavorite = vi.mocked(favoritesApi.createFavorite);
const fetchFavorite = vi.mocked(favoritesApi.fetchFavorite);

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
vi.mock("../../../context/AuthContext", () => ({ useAuth: () => ({ actingRoles: "analyst" }) }));
const filter = vi.hoisted(() => ({
  domains: ["sales", "hr"],
  checkedDomains: new Set(["sales", "hr"]),
  domainsEnabled: true,
  domainsPending: false,
  selectDomains: vi.fn(),
  setDomainMenuOpen: () => {},
}));
vi.mock("../../../context/DomainFilterContext", () => ({ useDomainFilter: () => filter }));
vi.mock("../GraphStage", () => ({ GraphStage: () => <div data-testid="scene" /> }));
vi.mock("../LaneStage", () => ({ LaneStage: () => <div data-testid="lanes" /> }));
vi.mock("../useOntology", () => ({
  useOntology: () => ({
    read: { all: FACTS, error: null, done: true },
    drawn: FACTS,
    query: () => ({ all: FACTS, onScope: () => undefined, text: null, language: null }),
  }),
}));
vi.mock("../useFocusCatalog", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../useFocusCatalog")>()),
  useFocusCatalog: () => ({ options: [], error: null }),
}));

import { GraphFavorite } from "../GraphFavorite";
import { OntologyView } from "../OntologyGraph";
import { OntologySnippet, ProductMapButton } from "./onPage";
import { expandedGraph, graphDiagramId } from "../expandedGraph";
import { productPreset, termPreset } from "../ontologyPresets";
import {
  ONTOLOGY_SETTINGS,
  PRODUCT_MAP_SETTINGS,
  savedGraphSettings,
  writeGraphSettings,
  type GraphKey,
} from "../../../pages/tables/profile3d/graphSettings";

const PRODUCT = productPreset("c360");
const PRODUCT_KEY = expandedGraph(PRODUCT, null).settingsKey;

/** Settings none of which is a default. */
const SETTINGS: GraphDiagramState["settings"] = {
  preset: "ontology",
  layers: ["ontology", "columns"],
  orphans: false,
  rotate: true,
  attraction: 1.5,
  grid: true,
  layout: "force",
  lateral: false,
  domains: ["sales"],
  edgeTypes: [],
  hiddenStatuses: ["draft"],
  tags: [],
  sensitivities: [],
  flat: false,
  depth: "3",
  includeParameterized: true,
  includeViews: true,
};

const opened = (objectId: string, state: Partial<GraphDiagramState> = {}): OpenedFavorite => ({
  id: 9,
  kind: "diagram",
  label: "Kept",
  language: null,
  text: null,
  objectId,
  createdAt: "2026-12-25T00:00:00Z",
  available: true,
  target: null,
  state: { settings: SETTINGS, focus: [], search: "", tickedDomains: ["sales"], ...state },
});

/** What the last press of a star kept. */
const kept = () => {
  const [label, target] = createFavorite.mock.calls.at(-1)!;
  return { label, target: target as { objectId: string; state: GraphDiagramState } };
};

const press = async (testId: string) => {
  const calls = createFavorite.mock.calls.length;
  const star = await screen.findByTestId(testId);
  await waitFor(() => expect(star).toBeEnabled());
  fireEvent.click(star);
  await waitFor(() => expect(createFavorite.mock.calls.length).toBe(calls + 1));
};

function Where() {
  const { search, state } = useLocation();
  return <div data-testid="where">{`${search} ${JSON.stringify(state)}`}</div>;
}

const open = (search: string, pressed: number | null) =>
  render(
    <>
      <GraphFavorite />
      <Where />
    </>,
    {
      initialEntries: [
        {
          pathname: "/data-products",
          search,
          state: pressed === null ? null : { favoriteOpened: pressed },
        },
      ],
    },
  );

beforeEach(() => {
  window.localStorage.clear();
  filter.selectDomains.mockClear();
  createFavorite.mockReset();
  createFavorite.mockResolvedValue({ ...opened("ontology"), label: "Kept" });
  fetchFavorite.mockReset();
});

describe("the star", () => {
  it("stands on the Ontology page's graph and its expanded view, named by the search", async () => {
    render(<OntologyView search="customer" onSearch={() => {}} />);
    await press("ontology-favorite");
    expect(kept().label).toBe("customer");
    expect(kept().target).toMatchObject({
      kind: "diagram",
      objectId: "ontology",
      state: { search: "customer", focus: [], tickedDomains: ["sales", "hr"] },
    });
    fireEvent.click(screen.getByTestId("ontology-expand"));
    expect(await screen.findByTestId("graph3d-favorite")).toBeInTheDocument();
  });

  it("stands on the Product map, named by it", async () => {
    render(<ProductMapButton />);
    fireEvent.click(screen.getByTestId("product-map-open"));
    await press("graph3d-favorite");
    expect(kept().label).toBe("Product map");
    expect(kept().target.objectId).toBe("product-map");
  });

  it("stands on a product's expanded graph, not on its snippet, named by the product", async () => {
    render(<OntologySnippet preset={PRODUCT} name="customer_360" testId="snip" />);
    await screen.findByTestId("snip-dimension");
    expect(screen.queryByTestId("snip-favorite")).toBeNull();
    fireEvent.click(screen.getByTestId("snip-expand"));
    const star = await screen.findByTestId("graph3d-favorite");
    expect(star.parentElement).toContainElement(screen.getByTestId("graph3d-dimension"));
    await press("graph3d-favorite");
    expect(kept().label).toBe(FACTS.nodes.find((n) => n.id === "p:c360")!.label);
    expect(kept().target).toMatchObject({ objectId: "p:c360", state: { focus: ["p:c360"] } });
  });

  it("names a term's graph by its term", () => {
    expect(graphDiagramId(expandedGraph(termPreset(14), null).settingsKey)).toBe("term:14");
  });

  it("keeps the graph's settings as they stand, the defaults among them", async () => {
    writeGraphSettings(PRODUCT_MAP_SETTINGS, { flat: false, depth: "2", grid: true });
    render(<ProductMapButton />);
    fireEvent.click(screen.getByTestId("product-map-open"));
    await press("graph3d-favorite");
    const { settings } = kept().target.state;
    expect(settings).toMatchObject({ flat: false, depth: "2", grid: true, includeViews: false });
    expect(Object.keys(settings).sort()).toEqual(Object.keys(SETTINGS).sort());
  });
});

describe("a graph that is in Favorites", () => {
  it("has its star filled in, and hollow once a setting changes", async () => {
    const { state, ...listed } = opened("p:c360", { focus: ["p:c360"] });
    vi.mocked(favoritesApi.fetchFavorites).mockResolvedValueOnce({ favorites: [listed] });
    fetchFavorite.mockResolvedValue({ ...listed, state });
    filter.checkedDomains = new Set(["sales"]);
    open("?favorite=9", 1);
    const star = await screen.findByTestId("graph3d-favorite");
    await waitFor(() => expect(star).toHaveAttribute("data-filled", "true"));
    fireEvent.click(screen.getByRole("radio", { name: "2D" }));
    await waitFor(() => expect(star).toHaveAttribute("data-filled", "false"));
    filter.checkedDomains = new Set(["sales", "hr"]);
  });
});

describe("a graph's favorite opened", () => {
  it.each<[string, GraphKey]>([
    ["product-map", PRODUCT_MAP_SETTINGS],
    ["p:c360", PRODUCT_KEY],
    ["term:14", expandedGraph(termPreset(14), null).settingsKey],
  ])("%s: puts back every setting, whatever was set since", async (objectId, key) => {
    writeGraphSettings(key, { flat: true, depth: "1", layout: "layered", tags: ["pii"] });
    fetchFavorite.mockResolvedValue(opened(objectId));
    open("?favorite=9", 1);
    expect(await screen.findByTestId("graph3d-dimension")).toBeInTheDocument();
    expect(savedGraphSettings(key)).toEqual(SETTINGS);
    expect(filter.selectDomains).toHaveBeenCalledWith(["sales"]);
    expect(screen.getByRole("radio", { name: "3D" })).toBeChecked();
    // What it opened as is what a press of its star would keep again.
    await press("graph3d-favorite");
    expect(kept().target).toMatchObject({ objectId, state: { settings: SETTINGS } });
  });

  it("ontology: restates the graph already open on the page, and drops the link", async () => {
    writeGraphSettings(ONTOLOGY_SETTINGS, { flat: true, layout: "layered" });
    fetchFavorite.mockResolvedValue(opened("ontology", { search: "customer" }));
    const search = vi.fn();
    render(
      <>
        <GraphFavorite onOntology={search} />
        <OntologyView search="customer" onSearch={() => {}} />
        <Link to="?favorite=9" state={{ favoriteOpened: 1 }}>
          press
        </Link>
        <Where />
      </>,
    );
    await screen.findByTestId("ontology-dimension");
    expect(screen.getByRole("radio", { name: "2D" })).toBeChecked();
    fireEvent.click(screen.getByText("press"));
    await waitFor(() => expect(screen.getByRole("radio", { name: "3D" })).toBeChecked());
    expect(search).toHaveBeenCalledWith("customer");
    await waitFor(() => expect(screen.getByTestId("where")).not.toHaveTextContent("favorite=9"));
    await press("ontology-favorite");
    expect(kept().target.state.settings).toEqual(SETTINGS);
  });

  it("opens on every term and product it was focused on", async () => {
    const focus = ["p:c360", "term:customer"];
    fetchFavorite.mockResolvedValue(opened("p:c360", { focus }));
    open("?favorite=9", 1);
    await press("graph3d-favorite");
    expect(kept().target.state.focus).toEqual(focus);
  });

  it("reloaded, stands on its focus and leaves the settings the reader changed since", async () => {
    fetchFavorite.mockResolvedValue(opened("p:c360", { focus: ["p:c360"] }));
    const first = open("?favorite=9", 1);
    await screen.findByTestId("graph3d-dimension");
    // The page's link is the graph's own from here (REQ-2136): neither the favorite, which is one
    // person's, nor the press is in it.
    const where = screen.getByTestId("where");
    await waitFor(() => expect(where).toHaveTextContent(/graph=p%3Ac360.*g\.hops=3.* null$/));
    expect(where).not.toHaveTextContent("favorite");
    fireEvent.click(screen.getByRole("radio", { name: "4" }));
    await waitFor(() => expect(where).toHaveTextContent("g.hops=4"));
    const link = (where.textContent as string).split(" ")[0];
    first.unmount();
    filter.selectDomains.mockClear();
    open(link, null);
    await press("graph3d-favorite");
    expect(kept().target.state).toMatchObject({ focus: ["p:c360"], settings: { depth: "4" } });
    expect(filter.selectDomains).not.toHaveBeenCalled();
  });

  it("closed, leaves the page's link without it", async () => {
    fetchFavorite.mockResolvedValue(opened("p:c360", { focus: ["p:c360"] }));
    open("?product=c360&favorite=9", 1);
    await screen.findByTestId("graph3d-dimension");
    fireEvent.keyDown(screen.getByTestId("graph3d-dimension"), { key: "Escape" });
    await waitFor(() =>
      expect(screen.getByTestId("where")).toHaveTextContent("?product=c360 null"),
    );
    await waitFor(() => expect(screen.queryByTestId("graph3d-dimension")).toBeNull());
  });

  it("says why when the person can no longer open it", async () => {
    fetchFavorite.mockResolvedValue({ ...opened("p:c360"), available: false, state: null });
    open("?favorite=9", 1);
    expect(await screen.findByTestId("graph-favorite-error")).toHaveTextContent(
      "You can no longer open this",
    );
    expect(filter.selectDomains).not.toHaveBeenCalled();
  });
});
