// Copyright (c) 2026 Kenneth Stott
// Canary: 520081dd-6c74-4018-a75c-29b4baa97a4a
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2367: the Glossary book holds 10,000 terms and draws one page of entries. Its letter bar
// and its related-term links turn to the page that holds the entry; its search covers every term.

import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { fireEvent, render, screen } from "../../../test-utils/render";
import type { GlossaryEntries } from "../../../api/glossary";

vi.mock("../../../context/AuthContext", () => ({
  useAuth: () => ({ capabilities: ["glossary_read"] }),
}));

import { GlossaryPage } from "../GlossaryPage";

const COUNT = 10_000;
const LETTERS = "abcdefghijklmnopqrstuvwxyz";
const pad = (i: number) => String(i).padStart(5, "0");
const DATA: GlossaryEntries = {
  terms: Array.from({ length: COUNT }, (_, i) => ({
    id: i + 1,
    name: `${LETTERS[Math.floor((i * 26) / COUNT)]}word ${pad(i)}`,
    definition: `term number ${i}`,
    domains: ["sales"],
    changed_at: "2026-11-01T10:00:00Z",
  })),
  // The first term sees also the last one, which is on the book's last page.
  edges: [{ from_term_id: 1, to_term_id: COUNT, rel_type: "RELATED_TO" }],
};

let scrolled: ReturnType<typeof vi.fn<(arg?: boolean | ScrollIntoViewOptions) => void>>;
beforeEach(() => {
  vi.stubGlobal(
    "fetch",
    vi.fn(async () => new Response(JSON.stringify(DATA), { status: 200 })),
  );
  scrolled = vi.fn<(arg?: boolean | ScrollIntoViewOptions) => void>();
  Element.prototype.scrollIntoView = scrolled;
});
afterEach(() => vi.unstubAllGlobals());

const entries = () => document.querySelectorAll('[data-testid^="glossary-entry-"]');

describe("REQ-2367 the Glossary book with 10,000 terms", () => {
  it("draws one page of entries; the count covers them all", async () => {
    render(<GlossaryPage />);
    await screen.findByTestId("glossary-pager");
    expect(entries().length).toBe(50);
    expect(screen.getByTestId("glossary-count")).toHaveTextContent("10000 terms");
  });

  it("its letter bar turns to the page holding the letter", async () => {
    render(<GlossaryPage />);
    await screen.findByTestId("glossary-pager");
    expect(screen.queryByTestId("glossary-section-Z")).toBeNull();
    fireEvent.click(screen.getByTestId("glossary-letter-Z"));
    expect(await screen.findByTestId("glossary-section-Z")).toBeInTheDocument();
    expect(entries().length).toBeLessThanOrEqual(50);
    expect(scrolled).toHaveBeenCalled();
  });

  it("a related term on another page turns to it", async () => {
    render(<GlossaryPage />);
    await screen.findByTestId("glossary-pager");
    expect(screen.queryByTestId(`glossary-sense-${COUNT}`)).toBeNull();
    fireEvent.click(screen.getByTestId(`glossary-related-${COUNT}`));
    expect(await screen.findByTestId(`glossary-sense-${COUNT}`)).toBeInTheDocument();
    expect(scrolled).toHaveBeenCalled();
  });

  it("its search finds a term on a later page", async () => {
    render(<GlossaryPage />);
    await screen.findByTestId("glossary-pager");
    fireEvent.change(screen.getByTestId("glossary-search"), { target: { value: "09999" } });
    expect(screen.getByTestId(`glossary-sense-${COUNT}`)).toBeInTheDocument();
    expect(entries().length).toBe(1);
  });
});
