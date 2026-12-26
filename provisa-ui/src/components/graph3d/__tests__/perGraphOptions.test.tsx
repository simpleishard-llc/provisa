// Copyright (c) 2026 Kenneth Stott
// Canary: afab6f21-aa54-4c51-a758-573a17e5e657
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2174 (amended 2026-12-21, GRAPH OPTIONS PER GRAPH): each graph saves its own options and
// restores them when it is shown again; expanding a graph to its modal keeps that graph's options;
// a term's expanded graph opens in 2D. Driven through the snippet a term's page and a product's
// panel draw, and the modal it expands to.

import { describe, expect, it, vi } from "vitest";
import { fireEvent, render, screen, waitFor, within } from "../../../test-utils/render";
import { FACTS } from "./fixture";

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
// jsdom draws neither WebGL nor cytoscape's canvas; what matters here is the graph's controls.
vi.mock("../GraphStage", () => ({ GraphStage: () => <div data-testid="scene" /> }));
vi.mock("../LaneStage", () => ({ LaneStage: () => <div data-testid="lanes" /> }));
vi.mock("../useOntology", () => {
  // Each graph shown holds a parameterized table and a view, so it has both Include options.
  const kinds = ["t:lookup", "t:recent"];
  const edge = (kind: string, a: string, b: string) => ({ id: `${kind}:${a}>${b}`, a, b, kind });
  const all = {
    nodes: [
      ...FACTS.nodes,
      { id: "p:risk", type: "product", label: "risk", domains: [] },
      { id: "t:lookup", type: "table", label: "lookup", parameterized: true },
      { id: "t:recent", type: "table", label: "recent", view: '"sales"."recent"' },
      ...kinds.map((t) => ({ id: `c:${t}`, type: "column", label: "id", parent: t })),
    ],
    edges: [
      ...FACTS.edges,
      ...kinds.flatMap((t) => [
        edge("has_column", t, `c:${t}`),
        edge("term_binding", "term:customer", `c:${t}`),
        edge("term_binding", "term:party", `c:${t}`),
        edge("member", "p:c360", t),
        edge("member", "p:risk", t),
      ]),
    ],
  };
  return {
    useOntology: () => ({
      read: { all, error: null, done: true },
      drawn: all,
      query: () => ({ all, onScope: () => undefined, text: null, language: null }),
    }),
  };
});
vi.mock("../useFocusCatalog", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../useFocusCatalog")>()),
  useFocusCatalog: () => ({ options: [], error: null }),
}));

import { OntologySnippet } from "../OntologyGraph";
import { productPreset, termPreset, type SnippetPreset } from "../ontologyPresets";

describe("the options of each graph", () => {
  const CUSTOMER = { ...termPreset(0), focus: "term:customer" };
  const PARTY = { ...termPreset(0), focus: "term:party" };
  const C360 = productPreset("c360");
  const RISK = productPreset("risk");
  const show = async (preset: SnippetPreset) => {
    const view = render(<OntologySnippet preset={preset} name="g" testId="snip" />);
    await screen.findByTestId("snip-dimension");
    return view;
  };
  const expand = async () => {
    fireEvent.click(screen.getByTestId("snip-expand"));
    await screen.findByTestId("graph3d-dimension");
  };
  const radio = (id: string, control: string, name: string) =>
    within(screen.getByTestId(`${id}-${control}`)).getByRole("radio", { name, hidden: true });
  const box = (id: string, what: string) => screen.getByTestId(`${id}-include-${what}`);

  it.each([
    ["terms'", CUSTOMER, PARTY],
    ["products'", C360, RISK],
  ])("are kept apart for two %s graphs across a reload", async (_, one, two) => {
    const opening = one.flat ? "2D" : "3D";
    const other = one.flat ? "3D" : "2D";
    const first = await show(one);
    fireEvent.click(radio("snip", "depth", "3"));
    fireEvent.click(box("snip", "parameterized"));
    fireEvent.click(radio("snip", "dimension", other));
    first.unmount();
    const second = await show(two);
    expect(radio("snip", "depth", "1")).toBeChecked();
    expect(box("snip", "parameterized")).not.toBeChecked();
    expect(radio("snip", "dimension", opening)).toBeChecked();
    fireEvent.click(radio("snip", "depth", "2"));
    fireEvent.click(box("snip", "views"));
    second.unmount();
    const again = await show(one);
    expect(radio("snip", "depth", "3")).toBeChecked();
    expect(box("snip", "parameterized")).toBeChecked();
    expect(box("snip", "views")).not.toBeChecked();
    expect(radio("snip", "dimension", other)).toBeChecked();
    again.unmount();
    await show(two);
    expect(radio("snip", "depth", "2")).toBeChecked();
    expect(box("snip", "views")).toBeChecked();
    expect(box("snip", "parameterized")).not.toBeChecked();
  });

  it.each([
    ["term", CUSTOMER, PARTY],
    ["product", C360, RISK],
  ])(
    "are a %s's own when it is expanded, whatever another was given since",
    async (_, one, two) => {
      const first = await show(one);
      fireEvent.click(radio("snip", "depth", "2"));
      fireEvent.click(box("snip", "views"));
      first.unmount();
      const second = await show(two);
      fireEvent.click(radio("snip", "depth", "4"));
      fireEvent.click(box("snip", "parameterized"));
      second.unmount();
      await show(one);
      await expand();
      expect(radio("graph3d", "depth", "2")).toBeChecked();
      expect(box("graph3d", "views")).toBeChecked();
      expect(box("graph3d", "parameterized")).not.toBeChecked();
      // A change made expanded is that graph's too.
      fireEvent.click(radio("graph3d", "depth", "3"));
      expect(radio("snip", "depth", "3")).toBeChecked();
    },
  );

  it("open a term's expanded graph in 2D, though another term's was left in 3D", async () => {
    const first = await show(CUSTOMER);
    await expand();
    expect(radio("graph3d", "dimension", "2D")).toBeChecked();
    fireEvent.click(radio("graph3d", "dimension", "3D"));
    first.unmount();
    await show(PARTY);
    await expand();
    expect(radio("graph3d", "dimension", "2D")).toBeChecked();
  });

  it("follow the graph when the one shown becomes another in place", async () => {
    const view = await show(C360);
    fireEvent.click(radio("snip", "depth", "3"));
    view.rerender(<OntologySnippet preset={RISK} name="g" testId="snip" />);
    await waitFor(() => expect(radio("snip", "depth", "1")).toBeChecked());
    view.rerender(<OntologySnippet preset={C360} name="g" testId="snip" />);
    await waitFor(() => expect(radio("snip", "depth", "3")).toBeChecked());
  });

  // REQ-2174 (maintainer 2026-12-21, "also when expanding to modal use same options"): Related
  // tables is one of a product's graph's options, the same inline and expanded.
  describe("Related tables", () => {
    const related = (id: string) => screen.getByTestId(`${id}-related`);

    it("is on in a product's graph inline and expanded until it is turned off", async () => {
      await show(C360);
      expect(related("snip")).toBeChecked();
      await expand();
      expect(related("graph3d")).toBeChecked();
    });

    it("turned off inline is off expanded, and turned on expanded is on inline", async () => {
      await show(C360);
      fireEvent.click(related("snip"));
      expect(related("snip")).not.toBeChecked();
      await expand();
      expect(related("graph3d")).not.toBeChecked();
      fireEvent.click(related("graph3d"));
      expect(related("graph3d")).toBeChecked();
      expect(related("snip")).toBeChecked();
    });

    it("is kept apart for two products across a reload", async () => {
      const first = await show(C360);
      fireEvent.click(related("snip"));
      first.unmount();
      const second = await show(RISK);
      expect(related("snip")).toBeChecked();
      second.unmount();
      await show(C360);
      expect(related("snip")).not.toBeChecked();
      await expand();
      expect(related("graph3d")).not.toBeChecked();
    });

    it("is left as it was when another layer is chosen in the expanded graph", async () => {
      await show(C360);
      await expand();
      // Turned on in the expanded graph itself, whatever it opened with.
      if (!(related("graph3d") as HTMLInputElement).checked) fireEvent.click(related("graph3d"));
      expect(related("graph3d")).toBeChecked();
      fireEvent.click(screen.getByTestId("graph3d-layers-menu"));
      fireEvent.click(await screen.findByTestId("graph3d-layers-menu-option-data"));
      expect(related("graph3d")).toBeChecked();
      expect(related("snip")).toBeChecked();
    });

    it.each([
      ["on", false],
      ["off", true],
    ])("stays %s when the expanded graph's preset is changed", async (_, turnOff) => {
      await show(C360);
      if (turnOff) fireEvent.click(related("snip"));
      await expand();
      fireEvent.click(radio("graph3d", "preset", "Taxonomy"));
      fireEvent.click(radio("graph3d", "preset", "Ontology"));
      for (const id of ["graph3d", "snip"])
        expect((related(id) as HTMLInputElement).checked).toBe(!turnOff);
    });
  });
});
