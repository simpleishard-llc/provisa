// Copyright (c) 2026 Kenneth Stott
// Canary: c0f40d8a-0810-4f51-b597-57965295a467
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2367: the Library page holds 10,000 documents and draws one page of rows; its filter and
// sort run over all of them.

import { describe, it, expect, vi } from "vitest";
import { fireEvent, render, screen } from "../../test-utils/render";

const COUNT = 10_000;
const DOCUMENTS = Array.from({ length: COUNT }, (_, i) => ({
  id: i + 1,
  title: `doc_${String(i).padStart(5, "0")}`,
  source_kind: "url",
  source: `https://policies.example.com/${i}.html`,
  media_type: "text/html",
  status: "kept",
  index_status: "ready",
  index_error: null,
  index_step: null,
  index_done: null,
  index_total: null,
  terms_note: null,
  domains: ["sales"],
  passages: 2,
  added_by: "ada",
  added_at: "2026-10-20T09:12:00Z",
  refreshed_at: null,
  replaced_at: null,
}));

vi.mock("../../api/referenceLibrary", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../../api/referenceLibrary")>()),
  fetchLibrary: vi.fn(async () => DOCUMENTS),
  fetchCollections: vi.fn(async () => ({
    collections: [],
    defaults: { glob: "**/*", exclude_dirs: [".git"] },
  })),
}));
vi.mock("../../hooks/useAdminQueries", () => ({
  useDomains: () => ({ domains: [{ id: "sales", isSystem: false }] }),
}));
vi.mock("../../hooks/useCapability", () => ({ useCapability: () => true }));

import { LibraryPage } from "../library/LibraryPage";

// A name is a link for a viewer who may open its page (EntityLink); this one may open none.
vi.mock("../../context/AuthContext", () => ({ useAuth: () => ({ capabilities: [] }) }));

const rows = () => document.querySelectorAll("tbody tr.list-row");

describe("REQ-2367 LibraryPage with 10,000 documents", () => {
  it("draws at most one page of rows", async () => {
    render(<LibraryPage />);
    await screen.findByTestId("library-pager");
    expect(rows().length).toBe(50);
  });

  it("its filter finds a document on a later page", async () => {
    render(<LibraryPage />);
    await screen.findByTestId("library-pager");
    expect(screen.queryByTestId("reflib-row-10000")).toBeNull();
    fireEvent.change(screen.getByTestId("reflib-filter"), { target: { value: "doc_09999" } });
    expect(screen.getByTestId("reflib-row-10000")).toBeInTheDocument();
  });

  it("its sort orders across pages", async () => {
    render(<LibraryPage />);
    await screen.findByTestId("library-pager");
    fireEvent.click(screen.getByTestId("library-sort-title"));
    fireEvent.click(screen.getByTestId("library-sort-title"));
    expect(rows()[0]).toHaveAttribute("data-testid", "reflib-row-10000");
    expect(rows().length).toBe(50);
  });
});
