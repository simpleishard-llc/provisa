// Copyright (c) 2026 Kenneth Stott
// Canary: 0c91058c-c6ad-4774-8c1f-457c60a00c0c
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2277 (maintainer 2026-12-20, amended 2026-12-23): on the Ontology page the edge between the
// term list and the term's panel is dragged, or moved with the arrow keys, and the width is kept
// per browser. The panel is the list pages' own (SplitPane); its bounds are SplitPane.test.tsx's.

import { describe, it, expect, vi, beforeEach, afterEach } from "vitest";
import { render, screen, fireEvent } from "../test-utils/render";
import { GlossaryTab } from "../components/admin/GlossaryTab";
import type { GlossaryTermDetail, ListedGlossaryTerm } from "../api/glossary";

// jsdom draws no canvas: the term page's ontology snippet is tested on its own (TermDag.test.tsx).
vi.mock("../components/graph3d/OntologyGraph", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../components/graph3d/OntologyGraph")>()),
  OntologySnippet: () => null,
  OntologyView: () => <div data-testid="ontology-view" />,
}));
vi.mock("../components/admin/TermEditForm", () => ({
  TermEditForm: () => <div data-testid="term-edit-form" />,
}));
vi.mock("../components/admin/TermReadView", () => ({
  TermReadView: () => <div data-testid="term-read-view" />,
}));
vi.mock("../components/admin/FindTermsDialog", () => ({
  FindTermsDialog: () => <div data-testid="find-terms-dialog" />,
}));
vi.mock("../api/glossary", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../api/glossary")>()),
  // REQ-1592: the author/expert picker's roster.
  listAttributablePeople: vi.fn(async () => []),
  listGlossaryTerms: vi.fn(),
  fetchGlossaryTerm: vi.fn(),
  fetchGlossaryFindings: vi.fn(async () => []),
}));
vi.mock("@mantine/notifications", () => ({ notifications: { show: vi.fn() } }));
const auth = { capabilities: ["glossary_read", "glossary_rw"], activeOrgId: "acme" };
vi.mock("../context/AuthContext", () => ({ useAuth: () => auth }));
const filter = {
  domains: [],
  setDomains: () => {},
  selectedDomain: "all",
  setSelectedDomain: () => {},
  checkedDomains: new Set<string>(),
  toggleDomain: () => {},
  ensureDomainChecked: () => {},
  domainsEnabled: false,
};
vi.mock("../context/DomainFilterContext", () => ({ useDomainFilter: () => filter }));

import { fetchGlossaryTerm, listGlossaryTerms } from "../api/glossary";

/** jsdom lays nothing out: the row the list and the panel share is this wide. */
const ROW = 1400;

async function openPanel() {
  const view = render(<GlossaryTab />, { initialEntries: ["/context/ontology?term=1"] });
  await screen.findByTestId("term-read-view");
  const panel = screen.getByTestId("glossary-panel-panel");
  // What the panel measures on screen is the width it was given.
  Object.defineProperty(panel, "offsetWidth", { configurable: true, get: () => width(panel) });
  return { view, handle: screen.getByTestId("glossary-panel-handle"), panel };
}

const width = (panel: HTMLElement) => parseFloat(panel.style.width);

/** Drags the handle to `x`: the panel's left edge follows it. */
function dragTo(handle: HTMLElement, x: number) {
  fireEvent.pointerDown(handle, { clientX: 900 });
  fireEvent.pointerMove(window, { clientX: x });
  fireEvent.pointerUp(window);
}

beforeEach(() => {
  localStorage.clear();
  vi.spyOn(HTMLElement.prototype, "clientWidth", "get").mockReturnValue(ROW);
  vi.spyOn(HTMLElement.prototype, "getBoundingClientRect").mockReturnValue({
    left: 0,
    right: ROW,
    width: ROW,
  } as DOMRect);
  const term = {
    id: 1,
    name: "Revenue",
    status: "approved",
    grounded_to: null,
    relationships: 0,
  } as ListedGlossaryTerm;
  vi.mocked(listGlossaryTerms).mockResolvedValue([term]);
  vi.mocked(fetchGlossaryTerm).mockResolvedValue({
    ...term,
    domains: [],
    refs: [],
    command_refs: [],
    edges_out: [],
    edges_in: [],
    table_relationships: [],
    edges_rejected: [],
    uncovered: [],
    experts: [],
    tags: [],
    pending_on: [],
    grounding_metrics: [],
    curatable: true,
    measured_by: [],
  } as unknown as GlossaryTermDetail);
});

afterEach(() => {
  vi.restoreAllMocks();
});

describe("the edge between the Ontology page's term list and its panel", () => {
  it("is a splitter reached by keyboard", async () => {
    const { handle } = await openPanel();
    expect(handle).toHaveAttribute("role", "separator");
    expect(handle).toHaveAttribute("aria-orientation", "vertical");
    expect(handle).toHaveAttribute("tabindex", "0");
  });

  it("moves with a drag", async () => {
    const { handle, panel } = await openPanel();
    dragTo(handle, 800);
    const wide = width(panel);
    dragTo(handle, 950);
    expect(width(panel)).toBeLessThan(wide);
  });

  it("moves with the arrow keys", async () => {
    const { handle, panel } = await openPanel();
    const before = width(panel);
    fireEvent.keyDown(handle, { key: "ArrowLeft" });
    expect(width(panel)).toBeGreaterThan(before);
    fireEvent.keyDown(handle, { key: "ArrowRight" });
    expect(width(panel)).toBe(before);
  });

  it("keeps its place over a reload", async () => {
    const first = await openPanel();
    dragTo(first.handle, 800);
    const kept = width(first.panel);
    first.view.unmount();
    const { panel } = await openPanel();
    expect(width(panel)).toBe(kept);
  });
});
