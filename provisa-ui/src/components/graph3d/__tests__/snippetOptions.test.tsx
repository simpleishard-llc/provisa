// Copyright (c) 2026 Kenneth Stott
// Canary: 77647a81-ee5d-48d8-a019-3edb34c984eb
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// Maintainer 2026-12-21: a term's or a product's graph, expanded from its page, opens with the
// inline graph's options -- hops, Include parameterized tables, Include views, 2D/3D -- and a
// change in either shows in the other: both keep them under the one graph's key, opening from the
// same defaults. The rest of the expanded graph's settings stay its own.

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
vi.mock("../../../context/DomainFilterContext", () => ({
  useDomainFilter: () => ({ domains: [], checkedDomains: null, domainsEnabled: false }),
}));
interface Drawn {
  settingsKey: unknown;
  optionsKey?: unknown;
  opensFlat?: boolean;
  depth: number;
}
// Each graph drawn, by its test id, with the keys and defaults its options come from.
const drawn = vi.hoisted(() => ({ props: new Map<string, Drawn>() }));
vi.mock("../GraphExplorer", () => ({
  GraphExplorer: (p: Drawn & { testId: string; onExpand?: () => void }) => {
    drawn.props.set(p.testId, p);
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
import { productPreset, termPreset } from "../ontologyPresets";

/** The key a graph's options are kept under: its own settings' unless it names another. */
const optionsOf = (p: Drawn) => p.optionsKey ?? p.settingsKey;

describe("an expanded graph's options", () => {
  it.each([
    ["a term's", termPreset(5)],
    ["a product's", productPreset("orders")],
  ])("are %s inline graph's, from the same defaults", async (_, preset) => {
    drawn.props.clear();
    render(<OntologySnippet preset={preset} name="vet" testId="snip" />);
    fireEvent.click(await screen.findByTestId("snip-expand"));
    await waitFor(() => expect(drawn.props.has("graph3d")).toBe(true));
    const inline = drawn.props.get("snip") as Drawn;
    const big = drawn.props.get("graph3d") as Drawn;
    expect(optionsOf(big)).toEqual(optionsOf(inline));
    expect(Boolean(big.opensFlat)).toBe(Boolean(inline.opensFlat));
    expect(big.depth).toBe(inline.depth);
    // The expanded graph's other settings (layers, filters) are not the inline graph's.
    expect(big.settingsKey).not.toEqual(inline.settingsKey);
  });

  // REQ-2174 (amended 2026-12-21, GRAPH OPTIONS PER GRAPH), superseding one set for every term's.
  it.each([
    ["term", termPreset(5), termPreset(6)],
    ["product", productPreset("orders"), productPreset("returns")],
  ])("are each %s graph's own", async (_, one, two) => {
    drawn.props.clear();
    const first = render(<OntologySnippet preset={one} name="a" testId="snip" />);
    const kept = optionsOf(drawn.props.get("snip") as Drawn);
    first.unmount();
    render(<OntologySnippet preset={two} name="b" testId="snip" />);
    expect(optionsOf(drawn.props.get("snip") as Drawn)).not.toEqual(kept);
  });
});
