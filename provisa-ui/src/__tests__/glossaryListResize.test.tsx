// Copyright (c) 2026 Kenneth Stott
// Canary: 0c91058c-c6ad-4774-8c1f-457c60a00c0c
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2277 (maintainer 2026-12-20): the Ontology page's term list, the column at the left of the
// term detail, is resized at its right edge by dragging or with the arrow keys (SplitHandle,
// useResizableSize), within its least and most widths, and the width is kept per browser.

import { describe, it, expect, vi, beforeEach, afterEach } from "vitest";
import { render, screen, fireEvent } from "../test-utils/render";
import { GlossaryTab } from "../components/admin/GlossaryTab";
import { getStored, setStored } from "../lib/browserStorage";
import {
  TERM_DETAIL_MIN,
  TERM_LIST_MAX,
  TERM_LIST_MIN,
  TERM_LIST_WIDTH,
  TERM_LIST_WIDTH_KEY,
} from "../components/admin/termListWidth";
import type { GlossaryTermSummary } from "../api/glossary";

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

import { listGlossaryTerms } from "../api/glossary";

/** jsdom lays nothing out: give an element the size a browser would report. */
function size(el: Element, props: Record<string, number>) {
  for (const [name, value] of Object.entries(props)) {
    Object.defineProperty(el, name, { configurable: true, value });
  }
}

/** The list, its handle and its row, laid out as a browser would in a row `rowWidth` wide. */
async function openList(rowWidth = 1400) {
  const view = render(<GlossaryTab />);
  await screen.findByText("Revenue");
  const list = screen.getByTestId("glossary-list");
  size(list.parentElement as HTMLElement, { clientWidth: rowWidth });
  list.getBoundingClientRect = vi.fn(() => ({ left: 100 }) as DOMRect);
  // What the list measures on screen is the width it was given.
  Object.defineProperty(list, "offsetWidth", {
    configurable: true,
    get: () => parseFloat(list.style.width),
  });
  return { view, list, handle: screen.getByTestId("glossary-list-handle") };
}

/** Drags the handle so the list's right edge lands at `x`. */
function dragTo(handle: HTMLElement, x: number) {
  fireEvent.pointerDown(handle, { clientX: 100 + TERM_LIST_WIDTH });
  fireEvent.pointerMove(window, { clientX: x });
  fireEvent.pointerUp(window);
}

beforeEach(() => {
  localStorage.clear();
  vi.mocked(listGlossaryTerms).mockResolvedValue([
    { id: 1, name: "Revenue", status: "approved" } as GlossaryTermSummary,
  ]);
});

afterEach(() => vi.clearAllMocks());

describe("the Ontology page's term list column", () => {
  it("starts at its default width, with a handle at its right edge", async () => {
    const { list, handle } = await openList();
    expect(list.style.width).toBe(`${TERM_LIST_WIDTH}px`);
    expect(handle).toHaveAttribute("role", "separator");
    expect(handle).toHaveAttribute("aria-orientation", "vertical");
    expect(handle).toHaveAttribute("tabindex", "0");
    expect(list.nextElementSibling).toBe(handle);
  });

  it("is widened and narrowed by dragging its handle", async () => {
    const { list, handle } = await openList();
    dragTo(handle, 100 + 500);
    expect(list.style.width).toBe("500px");
    dragTo(handle, 100 + 300);
    expect(list.style.width).toBe("300px");
  });

  it("is widened and narrowed with the arrow keys", async () => {
    const { list, handle } = await openList();
    fireEvent.keyDown(handle, { key: "ArrowRight" });
    expect(list.style.width).toBe(`${TERM_LIST_WIDTH + 32}px`);
    fireEvent.keyDown(handle, { key: "ArrowLeft" });
    fireEvent.keyDown(handle, { key: "ArrowLeft" });
    expect(list.style.width).toBe(`${TERM_LIST_WIDTH - 32}px`);
  });

  it("keeps its width over a reload", async () => {
    const first = await openList();
    dragTo(first.handle, 100 + 520);
    expect(getStored(TERM_LIST_WIDTH_KEY)).toBe("520");
    first.view.unmount();
    const { list } = await openList();
    expect(list.style.width).toBe("520px");
  });

  it("is never narrower than its least width", async () => {
    const { list, handle } = await openList();
    dragTo(handle, 100 + 40);
    expect(list.style.width).toBe(`${TERM_LIST_MIN}px`);
    fireEvent.keyDown(handle, { key: "ArrowLeft" });
    expect(list.style.width).toBe(`${TERM_LIST_MIN}px`);
  });

  it("is never wider than its most width in a wide row", async () => {
    const { list, handle } = await openList(1900);
    dragTo(handle, 100 + 1500);
    expect(list.style.width).toBe(`${TERM_LIST_MAX}px`);
    fireEvent.keyDown(handle, { key: "ArrowRight" });
    expect(list.style.width).toBe(`${TERM_LIST_MAX}px`);
  });

  it("is dragged no wider than leaves the rest of its row its least width", async () => {
    const { list, handle } = await openList(1000);
    dragTo(handle, 100 + 900);
    expect(list.style.width).toBe(`${1000 - TERM_DETAIL_MIN}px`);
  });

  it("yields a width kept in a wider window to the rest of its row's least width", async () => {
    setStored(TERM_LIST_WIDTH_KEY, String(TERM_LIST_MAX));
    const { list } = await openList(900);
    expect(list.style.maxWidth).toBe(`calc(100% - ${TERM_DETAIL_MIN}px)`);
    expect(list.style.minWidth).toBe(`${TERM_LIST_MIN}px`);
  });

  it("opens at a kept width", async () => {
    setStored(TERM_LIST_WIDTH_KEY, "460");
    const { list } = await openList();
    expect(list.style.width).toBe("460px");
  });
});
