// Copyright (c) 2026 Kenneth Stott
// Canary: 9a4d2f71-6e38-4b15-8c02-d7f3a1e5b694
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-1723, REQ-2143 (amended 2026-12-07): a term's graph, expanded from its page ("<term>: graph"),
// holds the navbar's domains, as the Ontology page's view does: its graph -- its focus and the rest
// of the model it shows on asking -- reads within them. The maintainer chose domains and the
// expanded term graph still drew tables of other domains.

import { describe, expect, it, vi } from "vitest";
import { fireEvent, render, screen, waitFor } from "../../../test-utils/render";
import { DATA } from "./fixture";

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
const nav = vi.hoisted(() => ({
  value: {
    domains: ["sales", "finance", "hr"],
    checkedDomains: new Set(["finance"]),
    domainsEnabled: true,
  },
}));
vi.mock("../../../context/DomainFilterContext", () => ({ useDomainFilter: () => nav.value }));
// Each graph drawn, by its test id, with the domains it was bounded by.
const drawn = vi.hoisted(() => ({ within: new Map<string, unknown>() }));
vi.mock("../GraphExplorer", () => ({
  GraphExplorer: (p: { testId: string; within?: unknown; onExpand?: () => void }) => {
    drawn.within.set(p.testId, p.within ?? null);
    return (
      <button data-testid={`${p.testId}-expand`} onClick={() => p.onExpand?.()}>
        expand
      </button>
    );
  },
}));
vi.mock("../useOntology", () => ({
  useOntology: () => ({
    read: { all: DATA, error: null, done: true },
    drawn: DATA,
    query: (all: unknown) => ({ all }),
  }),
}));
vi.mock("../useFocusCatalog", () => ({
  useFocusCatalog: () => ({ options: [], error: null }),
}));

import { OntologySnippet } from "../OntologyGraph";
import { termPreset } from "../ontologyPresets";

describe("a term's graph expanded", () => {
  it("is bounded by the navbar's domains, the rest of the model included", async () => {
    render(<OntologySnippet preset={termPreset(5)} name="vet" testId="term-graph" />);
    fireEvent.click(await screen.findByTestId("term-graph-expand"));
    // The expanded graph (graph3d): its focus and, on asking, the rest of the model, one view.
    await waitFor(() => expect(drawn.within.has("graph3d")).toBe(true));
    expect(drawn.within.get("graph3d")).toEqual(new Set(["finance"]));
  });
});
