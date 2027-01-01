// Copyright (c) 2026 Kenneth Stott
// Canary: 9d4e61b8-0c2f-4a75-b3e9-6f18d7a2c540
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2185 (amended 2026-12-24): a document's panel says what came of its last search for terms,
// updating by itself while one runs, and lists the terms found, each with its state: one in the
// ontology links to it, one waiting links to its place in the review queue, for a caller who may
// review.

import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { act, fireEvent, render, screen, within } from "../test-utils/render";

const api = vi.hoisted(() => ({ fetchDocumentTerms: vi.fn() }));
vi.mock("../api/referenceLibrary", () => api);

import type { DocumentTerms, LibraryDocument } from "../api/referenceLibrary";
import { DocumentTermsFound } from "../pages/library/LibraryTerms";

const DOC = { id: 3, refreshed_at: null, replaced_at: null } as LibraryDocument;
const NONE: DocumentTerms = {
  state: "not_run",
  reason: null,
  step: null,
  batch: null,
  batches: null,
  scan_id: null,
  found: 0,
  waiting: 0,
  terms: [],
};
const FOUND: DocumentTerms = {
  ...NONE,
  state: "done",
  scan_id: 7,
  found: 3,
  waiting: 1,
  terms: [
    { name: "client", state: "in_ontology", term_id: 30, term: "client", draft_id: null },
    { name: "customer", state: "other_name", term_id: 30, term: "client", draft_id: null },
    { name: "test", state: "waiting", term_id: null, term: null, draft_id: 11 },
  ],
};

async function show(came: DocumentTerms, canReview = true) {
  api.fetchDocumentTerms.mockResolvedValue(came);
  render(<DocumentTermsFound doc={DOC} canReview={canReview} />);
  return screen.findByTestId("reflib-terms");
}

beforeEach(() => api.fetchDocumentTerms.mockReset());
afterEach(() => vi.useRealTimers());

describe("what came of a document's terms", () => {
  it.each([
    [{ ...NONE }, "Terms not looked for yet."],
    [
      { ...NONE, reason: "No model is configured." },
      "Terms not looked for: No model is configured.",
    ],
    [{ ...NONE, state: "done" as const }, "The search found no terms."],
    [
      { ...NONE, state: "failed" as const, reason: "The model refused." },
      "The search for terms stopped: The model refused.",
    ],
    [
      { ...NONE, state: "running" as const, step: "reading" as const, batch: 2, batches: 5 },
      "Looking for terms. Reading part 2 of 5...",
    ],
    [FOUND, "Terms found: 3"],
  ])("says it: %#", async (came, said) => {
    expect(await show(came)).toHaveTextContent(said);
  });

  it("opens the terms that wait in the review queue from their count", async () => {
    await show(FOUND);
    const link = screen.getByTestId("reflib-terms-review");
    expect(link).toHaveTextContent("Waiting for review: 1");
    expect(link).toHaveAttribute("href", "/context/ontology?findTerms=7");
  });

  it("lists each term found with its state and where it is", async () => {
    await show(FOUND);
    const client = screen.getByTestId("reflib-term-client");
    expect(client).toHaveTextContent("In the ontology");
    expect(within(client).getByRole("link", { name: "client" })).toHaveAttribute(
      "href",
      "/context/ontology?term=30",
    );
    const customer = screen.getByTestId("reflib-term-customer");
    expect(within(customer).getByRole("link", { name: "Another name for client" })).toHaveAttribute(
      "href",
      "/context/ontology?term=30",
    );
    const waiting = screen.getByTestId("reflib-term-test");
    expect(within(waiting).getByRole("link", { name: "Waiting for review" })).toHaveAttribute(
      "href",
      "/context/ontology?findTerms=7&findTermsDraft=11",
    );
  });

  it("draws 50 of 1,000 terms, and keeps the page shown when it reads them again (REQ-2367)", async () => {
    vi.useFakeTimers();
    const tick = (ms: number) => act(async () => void (await vi.advanceTimersByTimeAsync(ms)));
    const of = (n: number): DocumentTerms => ({
      ...FOUND,
      found: n,
      terms: Array.from({ length: n }, (_, i) => ({
        name: `t${i}`,
        state: "waiting",
        term_id: null,
        term: null,
        draft_id: i,
      })),
    });
    const drawn = () => screen.getAllByTestId(/^reflib-term-t\d+$/).length;
    api.fetchDocumentTerms.mockImplementation(async () => of(1000));
    const { rerender } = render(<DocumentTermsFound doc={DOC} canReview />);
    await tick(0);
    expect(drawn()).toBe(50);
    fireEvent.click(
      within(screen.getByTestId("reflib-terms-pager")).getByRole("button", { name: "3" }),
    );
    expect(screen.getByTestId("reflib-term-t100")).toBeInTheDocument();
    const asked = api.fetchDocumentTerms.mock.calls.length;
    await tick(3000);
    expect(api.fetchDocumentTerms.mock.calls.length).toBe(asked + 1);
    expect(drawn()).toBe(50);
    expect(screen.getByTestId("reflib-term-t100")).toBeInTheDocument();
    // Another document's terms open on their first page; 50 need no pager.
    rerender(<DocumentTermsFound doc={{ ...DOC, id: 4 }} canReview />);
    await tick(0);
    expect(screen.getByTestId("reflib-term-t0")).toBeInTheDocument();
    api.fetchDocumentTerms.mockImplementation(async () => of(50));
    await tick(3000);
    expect(drawn()).toBe(50);
    expect(screen.queryByTestId("reflib-terms-pager")).toBeNull();
  });

  it("links no review for a reader who may not review", async () => {
    await show(FOUND, false);
    expect(screen.queryByTestId("reflib-terms-review")).toBeNull();
    expect(screen.getByTestId("reflib-terms")).toHaveTextContent("Waiting for review: 1");
    const waiting = screen.getByTestId("reflib-term-test");
    expect(waiting).toHaveTextContent("Waiting for review");
    expect(within(waiting).queryByRole("link")).toBeNull();
  });

  it("updates by itself from before the search starts until it is done", async () => {
    vi.useFakeTimers();
    api.fetchDocumentTerms
      .mockResolvedValueOnce(NONE)
      .mockResolvedValueOnce({ ...NONE, state: "running" })
      .mockResolvedValue(FOUND);
    render(<DocumentTermsFound doc={DOC} canReview />);
    const tick = (ms: number) => act(async () => void (await vi.advanceTimersByTimeAsync(ms)));
    await tick(0);
    expect(screen.getByTestId("reflib-terms")).toHaveAttribute("data-state", "not_run");
    await tick(3000);
    expect(screen.getByTestId("reflib-terms")).toHaveAttribute("data-state", "running");
    await tick(3000);
    expect(screen.getByTestId("reflib-terms")).toHaveTextContent("Terms found: 3");
  });

  it("follows a search however long it runs, and stops asking once nothing runs", async () => {
    vi.useFakeTimers();
    const tick = (ms: number) => act(async () => void (await vi.advanceTimersByTimeAsync(ms)));
    api.fetchDocumentTerms.mockResolvedValue({ ...NONE, state: "running" });
    render(<DocumentTermsFound doc={DOC} canReview />);
    await tick(600_000);
    const asked = api.fetchDocumentTerms.mock.calls.length;
    await tick(3000);
    expect(api.fetchDocumentTerms.mock.calls.length).toBe(asked + 1);

    api.fetchDocumentTerms.mockResolvedValue(FOUND);
    await tick(3000);
    const done = api.fetchDocumentTerms.mock.calls.length;
    await tick(60_000);
    expect(api.fetchDocumentTerms.mock.calls.length).toBe(done);
  });
});
