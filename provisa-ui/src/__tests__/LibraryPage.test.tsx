// Copyright (c) 2026 Kenneth Stott
// Canary: 1f8c4b27-6e3a-4d90-9b52-c7a0e8d3f614
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2185: the Library page lists the documents the caller may read under the shared filter; the
// selected one's panel shows it in section tabs and keeps, refreshes, replaces, rescopes or removes
// it; a document is added in one step, a file or a URL and its readers, and indexed in the
// background; and only the library-editing right sees the controls that change the library.

import { describe, it, expect, vi, beforeEach } from "vitest";
import { readFileSync } from "node:fs";
import { resolve } from "node:path";
import { act, fireEvent, render, screen, waitFor, within } from "../test-utils/render";
import { expectFilterFindsEveryCell } from "../test-utils/listFilter";

const api = vi.hoisted(() => ({
  fetchLibrary: vi.fn(),
  fetchLibraryDocument: vi.fn(),
  fetchCitedBy: vi.fn(),
  retryLibraryDocument: vi.fn(),
  addLibraryDocument: vi.fn(),
  setLibraryDomains: vi.fn(),
  keepLibraryDocument: vi.fn(),
  refreshLibraryDocument: vi.fn(),
  uploadLibraryVersion: vi.fn(),
  removeLibraryDocument: vi.fn(),
  requestLibraryDomains: vi.fn(),
  fetchReviewsDue: vi.fn(),
  fetchWritableDomains: vi.fn(),
  fetchCollections: vi.fn(),
  addLibraryCollection: vi.fn(),
  rescanLibraryCollection: vi.fn(),
  removeLibraryCollection: vi.fn(),
  saveLibraryMarkdown: vi.fn(),
  renameLibraryDocument: vi.fn(),
}));
vi.mock("../api/referenceLibrary", () => api);
vi.mock("../hooks/useAdminQueries", () => ({
  // REQ-2389: the files sources a folder is read through; a database is not one.
  useSources: () => ({
    sources: [
      { id: "docs", type: "files", isSystem: false },
      { id: "warehouse", type: "postgresql", isSystem: false },
    ],
  }),
  useDomains: () => ({
    domains: ["sales", "meta", "ontology", "ops", "finance"].map((id) => ({
      id,
      isSystem: id !== "sales" && id !== "finance",
    })),
  }),
}));

// REQ-2259 (amended 2026-12-04): the navbar Domains filter; unnarrowed unless a case sets it.
vi.mock("../context/DomainFilterContext", async () => ({
  useDomainFilter: (await import("../test-utils/navDomains")).useNavDomainFilter,
}));
import { navDomains } from "../test-utils/navDomains";

const rights = vi.hoisted(() => ({ canEdit: true }));
vi.mock("../hooks/useCapability", () => ({ useCapability: () => rights.canEdit }));

import { LibraryPage } from "../pages/library/LibraryPage";
import { scopeChange } from "../components/admin/referenceScope";
import { NAV_BAR } from "../components/navGroups";
import { entityHref, sectionMark } from "../lib/entityHref";
import { editorOf, languageOf, typeInto } from "../test-utils/codeEditor";

const URL_DOC = {
  id: 3,
  title: "Client onboarding policy",
  source_kind: "url",
  source: "https://policies.example.com/client.html",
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
  collection_id: null,
  member_path: null,
  authored: false,
};
const DEFAULTS = { glob: "**/*", exclude_dirs: [".git", "node_modules"] };
const PROPOSED = {
  ...URL_DOC,
  id: 2,
  title: "Payments standard",
  source_kind: "file",
  source: "payments.md",
  status: "proposed",
  domains: ["*"],
};

beforeEach(() => {
  Object.values(api).forEach((fn) => fn.mockReset());
  navDomains.reset();
  rights.canEdit = true;
  api.fetchWritableDomains.mockResolvedValue({ domains: ["sales", "finance"], whole_org: true });
  api.fetchCitedBy.mockResolvedValue({ terms: [], drifted: 0, tags: [], tag_assignments: [] });
  api.fetchLibrary.mockResolvedValue([URL_DOC, PROPOSED]);
  api.fetchCollections.mockResolvedValue({ collections: [], defaults: DEFAULTS });
  api.fetchLibraryDocument.mockImplementation(async (id: number) => ({
    ...(id === 3 ? URL_DOC : PROPOSED),
    passage_list: [
      {
        ordinal: 0,
        section: "Who is a Client",
        heading_path: "Who is a Client",
        page: null,
        parent: null,
        continues: false,
        text: "A Client holds an account.",
      },
    ],
  }));
});

describe("scopeChange", () => {
  it("lets the whole org stand alone", () => {
    expect(scopeChange(["sales"], ["sales", "*"])).toEqual(["*"]);
    expect(scopeChange(["*"], ["*", "finance"])).toEqual(["finance"]);
    expect(scopeChange(["sales"], ["sales", "finance"])).toEqual(["sales", "finance"]);
  });
});

describe("the Library in the app", () => {
  const SRC = resolve(__dirname, "..");
  const read = (path: string) => readFileSync(resolve(SRC, path), "utf-8");

  it("is the Documents page of the Context group, on the glossary's read right", () => {
    // REQ-2259: the library is the Context group's Documents page, at /context/documents.
    const context = NAV_BAR.find((e) => e.kind === "group" && e.group.id === "context");
    expect(context).toBeDefined();
    const documents =
      context!.kind === "group"
        ? context!.group.items.find((i) => i.to === "/context/documents")
        : undefined;
    expect(documents).toMatchObject({
      labelKey: "navBar.itemDocuments",
      capability: "glossary_read",
    });
    expect(read("App.tsx")).toMatch(
      /path="\/context\/documents"\s+element=\{\s+<CapabilityGate\s+capability="glossary_read"/,
    );
    expect(read("App.tsx")).not.toContain('path="/library"');
  });

  it("is no longer an Admin page", () => {
    expect(read("components/navGroups.ts")).not.toContain("reference-library");
    expect(read("pages/AdminPage.tsx")).not.toContain("Reference library");
    expect(read("App.tsx")).not.toContain("/admin/reference-library");
  });
});

describe("LibraryPage", () => {
  it("says why the page is there, in one line above the list", async () => {
    render(<LibraryPage />);
    expect(await screen.findByTestId("reflib-why")).toHaveTextContent(
      "Why: the documents that give your data its meaning",
    );
    expect(screen.getByTestId("page-title")).toHaveTextContent("Documents");
  });

  it("filters the list by title, source or reader", async () => {
    render(<LibraryPage />);
    await screen.findByTestId("reflib-row-3");
    fireEvent.change(screen.getByTestId("reflib-filter"), { target: { value: "payments" } });
    await waitFor(() => expect(screen.queryByTestId("reflib-row-3")).toBeNull());
    expect(screen.getByTestId("reflib-row-2")).toBeInTheDocument();
    fireEvent.change(screen.getByTestId("reflib-filter"), { target: { value: "sales" } });
    expect(await screen.findByTestId("reflib-row-3")).toBeInTheDocument();
    await waitFor(() => expect(screen.queryByTestId("reflib-row-2")).toBeNull());
  });

  it("finds each document by every text its row shows", async () => {
    api.fetchLibrary.mockResolvedValue([
      URL_DOC,
      {
        ...PROPOSED,
        index_status: "indexing",
        index_done: 3,
        index_total: 9,
      },
    ]);
    render(<LibraryPage />);
    await screen.findByTestId("reflib-row-2");
    await expectFilterFindsEveryCell(screen.getByTestId("reflib-filter"), () =>
      screen.getByTestId("reflib-table"),
    );
  });

  it("says nothing matches when the filter empties the list", async () => {
    render(<LibraryPage />);
    await screen.findByTestId("reflib-row-3");
    fireEvent.change(screen.getByTestId("reflib-filter"), {
      target: { value: "no-such-document" },
    });
    expect(await screen.findByTestId("reflib-empty")).toHaveTextContent(
      "No documents match the filter.",
    );
  });

  it("shows only what reading needs to a role without the library-editing right", async () => {
    rights.canEdit = false;
    render(<LibraryPage />);
    fireEvent.click(await screen.findByTestId("reflib-row-3"));
    await screen.findByTestId("reflib-detail-3");
    for (const control of ["reflib-add", "reflib-retrieval", "reflib-refresh", "reflib-remove"]) {
      expect(screen.queryByTestId(control)).toBeNull();
    }
    fireEvent.click(screen.getByTestId("reflib-tab-readers"));
    expect(await screen.findByTestId("reflib-readers-3")).toHaveTextContent("sales");
    expect(screen.queryByTestId("reflib-domains")).toBeNull();
  });

  it("shows a document's sections in one set of tabs", async () => {
    render(<LibraryPage />);
    fireEvent.click(await screen.findByTestId("reflib-row-3"));
    const detail = await screen.findByTestId("reflib-detail-3");
    for (const tab of ["overview", "sections", "cited", "readers"]) {
      expect(within(detail).getByTestId(`reflib-tab-${tab}`)).toBeInTheDocument();
    }
    expect(within(detail).getByTestId("reflib-read-3")).toHaveTextContent("Index status");
  });

  it("lists what cites a document and flags a drifted citation", async () => {
    api.fetchCitedBy.mockResolvedValue({
      drifted: 1,
      tags: [],
      tag_assignments: [],
      terms: [
        {
          term_id: 1,
          term: "Client",
          ordinal: 0,
          section: "Who is a Client",
          heading_path: "Part A > Who is a Client",
          page: null,
          quote: "A Client holds an account.",
          state: "current",
        },
        {
          term_id: 2,
          term: "Dormant",
          ordinal: 4,
          section: "Closing",
          heading_path: "Closing",
          page: null,
          quote: "A dormant account is closed.",
          state: "drifted",
        },
      ],
    });
    render(<LibraryPage />);
    fireEvent.click(await screen.findByTestId("reflib-row-3"));
    expect(await screen.findByTestId("reflib-drifted-count")).toHaveTextContent("1");
    fireEvent.click(screen.getByTestId("reflib-tab-cited"));
    expect(await screen.findByTestId("reflib-cite-1")).toHaveTextContent("Client");
    expect(screen.getByTestId("reflib-cite-1")).toHaveTextContent("Part A > Who is a Client");
    expect(screen.getByTestId("reflib-cite-2")).toHaveTextContent("A dormant account is closed.");
    expect(within(screen.getByTestId("reflib-cite-2")).getByTestId("reflib-drifted")).toBeTruthy();
    expect(within(screen.getByTestId("reflib-cite-1")).queryByTestId("reflib-drifted")).toBeNull();
  });

  it("lists the tags and the tag assignments that cite a document, each linked", async () => {
    const place = { text_sha256: "x", cited_by: null, cited_at: "2026-11-13T00:00:00" };
    api.fetchCitedBy.mockResolvedValue({
      drifted: 0,
      terms: [],
      tags: [
        {
          tag_id: "finance",
          section_heading: "Scope",
          heading_path: "Part A > Scope",
          section_page: null,
          state: "current",
          needs_review: false,
          ...place,
        },
      ],
      tag_assignments: [
        {
          tag_id: "finance",
          object_type: "table",
          object_key: "table:7",
          section_heading: null,
          heading_path: null,
          section_page: 4,
          state: "drifted",
          needs_review: true,
          ...place,
        },
      ],
    });
    render(<LibraryPage />);
    fireEvent.click(await screen.findByTestId("reflib-row-3"));
    await screen.findByTestId("reflib-detail-3");
    fireEvent.click(screen.getByTestId("reflib-tab-cited"));
    const definition = await screen.findByTestId("reflib-cite-tag-finance");
    expect(definition).toHaveTextContent("Part A > Scope");
    expect(within(definition).getByRole("link", { name: "finance" })).toHaveAttribute(
      "href",
      "/admin/tags?tag=finance",
    );
    const onObject = screen.getByTestId("reflib-cite-assignment-finance-table:7");
    expect(within(onObject).getByRole("link", { name: /7/ })).toHaveAttribute(
      "href",
      "/tables?table=7",
    );
    expect(onObject).toHaveTextContent("Page 4");
    expect(within(onObject).getByTestId("reflib-cite-drifted")).toBeInTheDocument();
  });

  it("says when nothing cites a document", async () => {
    render(<LibraryPage />);
    fireEvent.click(await screen.findByTestId("reflib-row-3"));
    await screen.findByTestId("reflib-detail-3");
    fireEvent.click(screen.getByTestId("reflib-tab-cited"));
    expect(await screen.findByTestId("reflib-cited-empty")).toBeInTheDocument();
  });

  it("shows indexing progress and reads the list again until it is ready", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    try {
      const indexing = {
        ...URL_DOC,
        index_status: "indexing",
        index_step: "indexing",
        index_done: 64,
        index_total: 128,
        passages: 0,
      };
      api.fetchLibrary.mockResolvedValueOnce([indexing]).mockResolvedValue([URL_DOC]);
      render(<LibraryPage />);
      expect(await screen.findByTestId("reflib-index-3")).toHaveTextContent("Indexing 64 of 128");
      await act(async () => {
        await vi.advanceTimersByTimeAsync(3100);
      });
      await waitFor(() => expect(screen.getByTestId("reflib-index-3")).toHaveTextContent("Ready"));
      const reads = api.fetchLibrary.mock.calls.length;
      await act(async () => {
        await vi.advanceTimersByTimeAsync(9000);
      });
      expect(api.fetchLibrary.mock.calls.length).toBe(reads);
    } finally {
      vi.useRealTimers();
    }
  });

  it("says a document's passages wait for it to be indexed, and does not read them", async () => {
    api.fetchLibrary.mockResolvedValue([
      { ...URL_DOC, index_status: "indexing", index_step: "reading", passages: 0 },
    ]);
    render(<LibraryPage />);
    fireEvent.click(await screen.findByTestId("reflib-row-3"));
    await screen.findByTestId("reflib-detail-3");
    fireEvent.click(screen.getByTestId("reflib-tab-sections"));
    expect(await screen.findByTestId("reflib-not-indexed")).toBeInTheDocument();
    expect(api.fetchLibraryDocument).not.toHaveBeenCalled();
    expect(api.fetchCitedBy).not.toHaveBeenCalled();
    expect(screen.queryByTestId("reflib-refresh")).toBeNull();
  });

  it("shows why a document failed and retries it", async () => {
    const failed = {
      ...URL_DOC,
      index_status: "failed",
      index_error: "the org has no vector model",
      passages: 0,
    };
    api.fetchLibrary.mockResolvedValue([failed]);
    api.retryLibraryDocument.mockResolvedValue({
      ...failed,
      index_status: "indexing",
      index_error: null,
    });
    render(<LibraryPage />);
    expect(await screen.findByTestId("reflib-index-3")).toHaveTextContent("Failed");
    fireEvent.click(screen.getByTestId("reflib-row-3"));
    expect(await screen.findByTestId("reflib-read-3")).toHaveTextContent(
      "the org has no vector model",
    );
    fireEvent.click(screen.getByTestId("reflib-retry"));
    await waitFor(() => expect(api.retryLibraryDocument).toHaveBeenCalledWith(3));
    await waitFor(() => expect(screen.getByTestId("reflib-index-3")).toHaveTextContent("Indexing"));
    expect(screen.queryByTestId("reflib-retry")).toBeNull();
  });

  it("says why a ready document's terms were not looked for", async () => {
    const noted = { ...URL_DOC, terms_note: "no model is named for term finding" };
    api.fetchLibrary.mockResolvedValue([noted]);
    render(<LibraryPage />);
    fireEvent.click(await screen.findByTestId("reflib-row-3"));
    expect(await screen.findByTestId("reflib-read-3")).toHaveTextContent(
      "no model is named for term finding",
    );
  });

  it("adds a document in one step, with no title to fill in, and selects it", async () => {
    const added = {
      ...URL_DOC,
      id: 9,
      title: "records.html",
      index_status: "indexing",
      passages: 0,
    };
    api.addLibraryDocument.mockResolvedValue(added);
    api.fetchLibrary.mockResolvedValueOnce([URL_DOC]).mockResolvedValue([added, URL_DOC]);
    render(<LibraryPage />);
    fireEvent.click(await screen.findByTestId("reflib-add"));
    expect(screen.queryByTestId("reflib-add-title")).toBeNull();
    fireEvent.click(screen.getByRole("radio", { name: "URL" }));
    fireEvent.change(screen.getByTestId("reflib-add-url"), {
      target: { value: "https://x.example.com/records.html" },
    });
    const field = screen.getByTestId("reflib-add-domains");
    fireEvent.click(field);
    const listbox = document.getElementById(field.getAttribute("aria-controls") ?? "");
    if (!listbox) throw new Error("Readers opened no list");
    // REQ-2282: the options arrive with the domains the person may write.
    fireEvent.click(await within(listbox).findByRole("option", { name: "sales", hidden: true }));
    fireEvent.click(screen.getByTestId("reflib-add-save"));
    await waitFor(() =>
      expect(api.addLibraryDocument).toHaveBeenCalledWith({
        url: "https://x.example.com/records.html",
        domains: ["sales"],
      }),
    );
    expect(await screen.findByTestId("reflib-detail-9")).toBeInTheDocument();
    expect(screen.getByTestId("reflib-index-9")).toHaveTextContent("Indexing");
  });

  it("offers no choice of retrieval: the library has one", async () => {
    render(<LibraryPage />);
    await screen.findByTestId("reflib-row-3");
    expect(screen.queryByTestId("reflib-retrieval")).toBeNull();
    expect(screen.queryByText("Retrieval")).toBeNull();
  });

  it("heads the page as the other list pages do: the filter beside the title, then + Document", async () => {
    render(<LibraryPage />);
    await screen.findByTestId("reflib-row-3");
    const filter = screen.getByTestId("reflib-filter");
    const header = filter.closest(".page-header");
    expect(header).not.toBeNull();
    expect(filter.closest("[data-toolbar], .page-actions")).toBeNull();
    const add = screen.getByTestId("reflib-add");
    expect(add).toHaveTextContent(/^\+ Document$/);
    expect(add.closest(".page-actions")?.parentElement).toBe(header);
  });

  it("lists each document with its source, index status and readers, marking a proposed one", async () => {
    render(<LibraryPage />);
    const row = await screen.findByTestId("reflib-row-3");
    expect(row).toHaveTextContent("Client onboarding policy");
    expect(row).toHaveTextContent("https://policies.example.com/client.html");
    expect(row).toHaveTextContent("Ready");
    expect(row).not.toHaveTextContent("Proposed");
    expect(row).toHaveTextContent("sales");
    const proposed = screen.getByTestId("reflib-row-2");
    expect(proposed).toHaveTextContent("Proposed");
    expect(proposed).toHaveTextContent("Whole organization");
  });

  it("shows a document's passages and refreshes a URL document", async () => {
    api.refreshLibraryDocument.mockResolvedValue({
      ...URL_DOC,
      refreshed_at: "2026-10-29T10:00:00Z",
    });
    render(<LibraryPage />);
    fireEvent.click(await screen.findByTestId("reflib-row-3"));
    const detail = await screen.findByTestId("reflib-detail-3");
    fireEvent.click(within(detail).getByTestId("reflib-tab-sections"));
    expect(await within(detail).findByText("A Client holds an account.")).toBeInTheDocument();
    expect(screen.queryByTestId("reflib-upload-version")).toBeNull();
    fireEvent.click(screen.getByTestId("reflib-refresh"));
    await waitFor(() => expect(api.refreshLibraryDocument).toHaveBeenCalledWith(3));
  });

  it("opens a section's link on the Sections tab, at the section", async () => {
    api.fetchLibraryDocument.mockResolvedValue({
      ...URL_DOC,
      passage_list: [
        {
          ordinal: 0,
          section: "Who is a Client",
          heading_path: "Who is a Client",
          page: null,
          parent: null,
          continues: false,
          text: "A Client holds an account.",
        },
        {
          ordinal: 1,
          section: "Scope",
          heading_path: "Scope",
          page: null,
          parent: null,
          continues: false,
          text: "Applies to all clients.",
        },
        {
          ordinal: 2,
          section: "Scope",
          heading_path: "Scope",
          page: null,
          parent: null,
          continues: false,
          text: "And their agents.",
        },
      ],
    });
    render(<LibraryPage />, {
      initialEntries: [entityHref("section", 3, undefined, sectionMark("Scope", null))],
    });
    const at = await screen.findByTestId("reflib-section-at");
    expect(at).toHaveTextContent("Applies to all clients.");
    expect(screen.getByTestId("reflib-tab-sections")).toHaveAttribute("aria-selected", "true");
    expect(screen.getAllByTestId("reflib-section-at")).toHaveLength(1);
  });

  it("shows each passage's full heading path and marks one continuing a paragraph", async () => {
    const at = { section: "Scope", page: null, parent: null };
    api.fetchLibraryDocument.mockResolvedValue({
      ...URL_DOC,
      passage_list: [
        {
          ...at,
          ordinal: 0,
          heading_path: "Part A > Scope",
          continues: false,
          text: "All clients",
        },
        { ...at, ordinal: 1, heading_path: "Part A > Scope", continues: true, text: "and agents." },
        { ...at, ordinal: 2, heading_path: "Part B > Scope", continues: false, text: "Suppliers." },
      ],
    });
    render(<LibraryPage />);
    fireEvent.click(await screen.findByTestId("reflib-row-3"));
    const detail = await screen.findByTestId("reflib-detail-3");
    fireEvent.click(within(detail).getByTestId("reflib-tab-sections"));
    expect(await within(detail).findByText("… and agents.")).toBeInTheDocument();
    expect(within(detail).getByText("All clients")).toBeInTheDocument();
    expect(within(detail).getAllByText("Part A > Scope")).toHaveLength(2);
    expect(within(detail).getByText("Part B > Scope")).toBeInTheDocument();
  });

  it("keeps or discards a proposed document", async () => {
    api.keepLibraryDocument.mockResolvedValue({ ...PROPOSED, status: "kept" });
    api.removeLibraryDocument.mockResolvedValue(undefined);
    render(<LibraryPage />);
    fireEvent.click(await screen.findByTestId("reflib-row-2"));
    expect(await screen.findByTestId("reflib-upload-version")).toBeInTheDocument();
    fireEvent.click(screen.getByTestId("reflib-keep"));
    await waitFor(() => expect(api.keepLibraryDocument).toHaveBeenCalledWith(2));
    await waitFor(() =>
      expect(screen.getByTestId("reflib-row-2")).not.toHaveTextContent("Proposed"),
    );
    expect(screen.queryByTestId("reflib-keep")).toBeNull();
    fireEvent.click(screen.getByTestId("reflib-remove"));
    fireEvent.click(await screen.findByTestId("reflib-confirm-confirm"));
    await waitFor(() => expect(api.removeLibraryDocument).toHaveBeenCalledWith(2));
    await waitFor(() => expect(screen.queryByTestId("reflib-row-2")).toBeNull());
  });

  it("offers eCFR's XML as a file it reads, as it reads an eCFR URL", async () => {
    render(<LibraryPage />);
    fireEvent.click(await screen.findByTestId("reflib-add"));
    const pickers = document.querySelectorAll<HTMLInputElement>('input[type="file"]');
    expect(pickers.length).toBeGreaterThan(0);
    pickers.forEach((picker) => expect(picker.accept.split(",")).toContain(".xml"));
    pickers.forEach((picker) => expect(picker.accept.split(",")).toContain(".xlsx"));
    expect(screen.getByRole("img", { name: /eCFR XML/ })).toBeInTheDocument();
  });

  it("offers the whole organization and the user's domains, never a system domain", async () => {
    render(<LibraryPage />);
    fireEvent.click(await screen.findByTestId("reflib-add"));
    const field = screen.getByTestId("reflib-add-domains");
    fireEvent.click(field);
    const listbox = document.getElementById(field.getAttribute("aria-controls") ?? "");
    if (!listbox) throw new Error("Domains opened no list");
    // REQ-2282: the options arrive with the domains the person may write.
    await within(listbox).findByRole("option", { name: "sales", hidden: true });
    const labels = within(listbox)
      .queryAllByRole("option", { hidden: true })
      .map((o) => o.textContent ?? "");
    expect(labels).toContain("sales");
    expect(labels).toContain("finance");
    expect(labels.some((l) => /whole/i.test(l))).toBe(true);
    expect(labels.filter((l) => ["meta", "ontology", "ops"].includes(l))).toEqual([]);
  });

  it("offers only the domains where the person may register tables (REQ-2282)", async () => {
    api.fetchWritableDomains.mockResolvedValue({ domains: ["finance"], whole_org: false });
    render(<LibraryPage />);
    fireEvent.click(await screen.findByTestId("reflib-add"));
    const field = screen.getByTestId("reflib-add-domains");
    await waitFor(() => expect(api.fetchWritableDomains).toHaveBeenCalled());
    fireEvent.click(field);
    const listbox = document.getElementById(field.getAttribute("aria-controls") ?? "");
    if (!listbox) throw new Error("Domains opened no list");
    await waitFor(() =>
      expect(
        within(listbox)
          .queryAllByRole("option", { hidden: true })
          .map((o) => o.textContent ?? ""),
      ).toEqual(["finance"]),
    );
  });

  it("keeps a held domain the person may not write, disabled (REQ-2282)", async () => {
    api.fetchWritableDomains.mockResolvedValue({ domains: ["finance"], whole_org: false });
    api.fetchLibraryDocument.mockResolvedValue({ ...URL_DOC, passage_list: [] });
    render(<LibraryPage />);
    fireEvent.click(await screen.findByTestId("reflib-row-3"));
    fireEvent.click(await screen.findByTestId("reflib-tab-readers"));
    const field = await screen.findByTestId("reflib-domains");
    await waitFor(() => expect(api.fetchWritableDomains).toHaveBeenCalled());
    fireEvent.click(field);
    const listbox = document.getElementById(field.getAttribute("aria-controls") ?? "");
    if (!listbox) throw new Error("Domains opened no list");
    await waitFor(() => {
      const options = within(listbox).queryAllByRole("option", { hidden: true });
      expect(options.map((o) => o.textContent ?? "")).toEqual(["sales", "finance"]);
      expect(options[0]).toHaveAttribute("data-combobox-disabled", "true");
    });
  });

  it("raises the document_domains request for a new domain set where the right is lacking (REQ-2282)", async () => {
    api.fetchWritableDomains.mockResolvedValue({ domains: ["sales"], whole_org: false });
    api.fetchLibraryDocument.mockResolvedValue({ ...URL_DOC, passage_list: [] });
    api.requestLibraryDomains.mockResolvedValue({ id: 41, status: "pending" });
    render(<LibraryPage />);
    fireEvent.click(await screen.findByTestId("reflib-row-3"));
    fireEvent.click(await screen.findByTestId("reflib-tab-readers"));
    fireEvent.click(await screen.findByTestId("reflib-request-domains"));
    const dialog = await screen.findByRole("dialog");
    expect(dialog).toHaveTextContent("Request a change of readers");
    // Unchanged, there is nothing to ask for.
    expect(within(dialog).getByTestId("reflib-request-send")).toBeDisabled();
    // The request may name a domain the person cannot write: every domain is offered.
    const field = within(dialog).getByTestId("reflib-request-domains-select");
    fireEvent.click(field);
    const listbox = document.getElementById(field.getAttribute("aria-controls") ?? "");
    if (!listbox) throw new Error("Readers opened no list");
    await waitFor(() =>
      expect(
        within(listbox)
          .queryAllByRole("option", { hidden: true })
          .map((o) => o.textContent ?? ""),
      ).toEqual(["Whole organization", "sales", "finance"]),
    );
    fireEvent.click(within(listbox).getByText("finance"));
    fireEvent.click(within(dialog).getByTestId("reflib-request-send"));
    await waitFor(() =>
      expect(api.requestLibraryDomains).toHaveBeenCalledWith(3, ["sales", "finance"]),
    );
    // The edit itself waits for the org admins: nothing was changed here.
    expect(api.setLibraryDomains).not.toHaveBeenCalled();
    const sent = await screen.findByTestId("reflib-request-sent");
    expect(sent).toHaveTextContent("Request 41 sent to the org admins.");
    expect(within(sent).getByRole("link", { name: "View request" })).toHaveAttribute(
      "href",
      "/admin/requests?request=41",
    );
  });

  it("offers no request to a person whose right reaches every domain (REQ-2282)", async () => {
    render(<LibraryPage />);
    fireEvent.click(await screen.findByTestId("reflib-row-3"));
    fireEvent.click(await screen.findByTestId("reflib-tab-readers"));
    await screen.findByTestId("reflib-domains");
    await waitFor(() => expect(api.fetchWritableDomains).toHaveBeenCalled());
    expect(screen.queryByTestId("reflib-request-domains")).toBeNull();
  });

  it("offers the request to a reader without the library-editing right (REQ-2282)", async () => {
    rights.canEdit = false;
    api.fetchWritableDomains.mockResolvedValue({ domains: [], whole_org: false });
    render(<LibraryPage />);
    fireEvent.click(await screen.findByTestId("reflib-row-3"));
    fireEvent.click(await screen.findByTestId("reflib-tab-readers"));
    expect(await screen.findByTestId("reflib-request-domains")).toBeInTheDocument();
    expect(screen.queryByTestId("reflib-domains")).toBeNull();
  });

  it("adds a document by its URL with its domains", async () => {
    api.addLibraryDocument.mockResolvedValue({ ...URL_DOC, id: 9, title: "Records schedule" });
    render(<LibraryPage />);
    fireEvent.click(await screen.findByTestId("reflib-add"));
    fireEvent.click(screen.getByRole("radio", { name: "URL" }));
    fireEvent.click(screen.getByTestId("reflib-add-save"));
    expect(await screen.findByText("Enter the document's URL.")).toBeInTheDocument();
    fireEvent.change(screen.getByTestId("reflib-add-url"), {
      target: { value: "https://x.example.com/records.html" },
    });
    fireEvent.click(screen.getByTestId("reflib-add-save"));
    expect(
      await screen.findByText("Choose at least one domain, or the whole organization."),
    ).toBeInTheDocument();
    expect(api.addLibraryDocument).not.toHaveBeenCalled();
  });

  // REQ-2282 (amended 2026-12-02): a document's sections are searched by the companion
  // embeddings of its domains' sections tables, so a document holds no embedding of its own.
  it("shows no embedding model and offers no Re-embed", async () => {
    api.fetchLibraryDocument.mockResolvedValue({ ...URL_DOC, passage_list: [] });
    render(<LibraryPage />);
    fireEvent.click(await screen.findByTestId("reflib-row-3"));
    const read = await screen.findByTestId("reflib-read-3");
    expect(read).not.toHaveTextContent("Embedding model");
    expect(screen.queryByTestId("reflib-reembed")).toBeNull();
    expect(screen.queryByTestId("reflib-reembed-all")).toBeNull();
    expect(screen.queryByTestId("reflib-stale-3")).toBeNull();
  });

  // REQ-2277 rule 8: the help is the page title's, read from the registry for /context/documents.
  it("carries the page's (?) help in its title", async () => {
    render(<LibraryPage />, { initialEntries: ["/context/documents"] });
    await screen.findByTestId("reflib-row-3");
    const help = screen.getByRole("button", { name: "About this page" });
    expect(screen.getByTestId("page-title")).toContainElement(help);
    fireEvent.click(help);
    const card = await screen.findByTestId("page-help-card");
    expect(card).toHaveTextContent("Not a document store.");
    expect(card).toHaveTextContent("search_reference_library");
    expect(card).toHaveTextContent("embedded again on their own when that model changes");
    expect(card).not.toHaveTextContent("Re-embed");
    expect(card).not.toHaveTextContent(/\bRAG\b/);
  });
});

// REQ-2259: Context Health's Documents count opens the Library at ?reviewsDue=1, the list narrowed
// to exactly the documents it counts.
describe("the documents with reviews due, from the URL", () => {
  beforeEach(() => {
    api.fetchReviewsDue.mockResolvedValue({
      documents: [{ id: 2, title: "Payments standard", reviews: 3 }],
    });
  });

  it("lists only the documents with reviews due, the filter shown on", async () => {
    render(<LibraryPage />, { initialEntries: ["/context/documents?reviewsDue=1"] });
    expect(await screen.findByTestId("reflib-row-2")).toBeInTheDocument();
    expect(screen.queryByTestId("reflib-row-3")).not.toBeInTheDocument();
    expect(screen.getByTestId("reflib-reviews-due-only")).toBeChecked();
  });

  it("lists every document without it, and reads no reviews", async () => {
    render(<LibraryPage />, { initialEntries: ["/context/documents"] });
    expect(await screen.findByTestId("reflib-row-3")).toBeInTheDocument();
    expect(screen.getByTestId("reflib-row-2")).toBeInTheDocument();
    expect(screen.getByTestId("reflib-reviews-due-only")).not.toBeChecked();
    expect(api.fetchReviewsDue).not.toHaveBeenCalled();
  });

  it("is turned on and off from the list", async () => {
    render(<LibraryPage />, { initialEntries: ["/context/documents"] });
    await screen.findByTestId("reflib-row-3");
    fireEvent.click(screen.getByTestId("reflib-reviews-due-only"));
    await waitFor(() => expect(screen.queryByTestId("reflib-row-3")).not.toBeInTheDocument());
    expect(screen.getByTestId("reflib-row-2")).toBeInTheDocument();
    fireEvent.click(screen.getByTestId("reflib-reviews-due-only"));
    expect(await screen.findByTestId("reflib-row-3")).toBeInTheDocument();
  });
});

// REQ-2259 (amended 2026-12-04): no domain filter of its own; the navbar Domains filter lists the
// documents related to a selected domain, a whole-org (*) document under every domain.
describe("the navbar Domains filter", () => {
  const FINANCE_DOC = { ...URL_DOC, id: 4, title: "Ledger rules", domains: ["finance"] };

  it("lists the documents of the selected domains and the whole org's, every one once cleared", async () => {
    api.fetchLibrary.mockResolvedValue([URL_DOC, PROPOSED, FINANCE_DOC]);
    navDomains.set(["sales", "finance"], ["finance"]);
    render(<LibraryPage />, { initialEntries: ["/context/documents"] });
    expect(await screen.findByTestId("reflib-row-4")).toBeInTheDocument();
    expect(screen.getByTestId("reflib-row-2")).toBeInTheDocument();
    expect(screen.queryByTestId("reflib-row-3")).not.toBeInTheDocument();
    act(() => navDomains.set(["sales", "finance"], []));
    expect(await screen.findByTestId("reflib-row-3")).toBeInTheDocument();
    expect(screen.getByTestId("reflib-row-4")).toBeInTheDocument();
  });

  it("brings a linked document of an unselected domain in by adding its domain", async () => {
    api.fetchLibrary.mockResolvedValue([URL_DOC, PROPOSED, FINANCE_DOC]);
    navDomains.set(["sales", "finance"], ["finance"]);
    render(<LibraryPage />, { initialEntries: ["/context/documents?document=3"] });
    await screen.findByTestId("reflib-row-4");
    fireEvent.click(await screen.findByRole("button", { name: "Add sales to the view" }));
    expect(await screen.findByTestId("reflib-row-3")).toBeInTheDocument();
    expect([...navDomains.checked()].sort()).toEqual(["finance", "sales"]);
  });
});

// REQ-2389: folders and GitHub repositories, each file a document of the list.
describe("folders and repositories", () => {
  const FOLDER = {
    id: 5,
    title: "docs/policies",
    source_kind: "folder",
    source_id: "docs",
    root: "policies",
    ref: null,
    token: null,
    glob: "**/*",
    exclude_dirs: [".git", "node_modules"],
    domains: ["sales"],
    last_commit: null,
    added_by: "ada",
    added_at: "2026-12-10T09:00:00Z",
    scan_status: "ready",
    scan_error: null,
    scanned_at: "2026-12-11T09:00:00Z",
    scan_report: {
      added: 2,
      changed: 1,
      unchanged: 4,
      retired: 1,
      skipped: [{ path: "broken.docx", reason: "could not be read" }],
      to_read: 3,
      read: 3,
    },
    documents: 6,
  };
  const MEMBER = {
    ...URL_DOC,
    id: 8,
    title: "Retention",
    source_kind: "folder",
    source: "/data/docs/policies/retention.md",
    collection_id: 5,
    member_path: "retention.md",
  };

  const pickReaders = async () => {
    const field = screen.getByTestId("reflib-add-domains");
    fireEvent.click(field);
    const listbox = document.getElementById(field.getAttribute("aria-controls") ?? "");
    if (!listbox) throw new Error("Readers opened no list");
    fireEvent.click(await within(listbox).findByRole("option", { name: "sales", hidden: true }));
  };

  it("adds a folder through a files source, with the default glob and excluded directories", async () => {
    api.addLibraryCollection.mockResolvedValue({
      ...FOLDER,
      scan_status: "scanning",
      scan_report: null,
      scanned_at: null,
    });
    render(<LibraryPage />);
    fireEvent.click(await screen.findByTestId("reflib-add"));
    fireEvent.click(screen.getByRole("radio", { name: "Folder" }));
    const source = screen.getByTestId("reflib-add-source");
    fireEvent.click(source);
    const options = document.getElementById(source.getAttribute("aria-controls") ?? "");
    if (!options) throw new Error("Files source opened no list");
    expect(within(options).queryByRole("option", { name: "warehouse", hidden: true })).toBeNull();
    fireEvent.click(within(options).getByRole("option", { name: "docs", hidden: true }));
    fireEvent.change(screen.getByTestId("reflib-add-root"), { target: { value: "policies" } });
    expect(screen.getByTestId("reflib-add-glob")).toHaveAttribute("placeholder", "**/*");
    expect(
      screen.getByTestId("reflib-add-exclude").closest(".mantine-TagsInput-root"),
    ).toHaveTextContent("node_modules");
    await pickReaders();
    fireEvent.click(screen.getByTestId("reflib-add-save"));
    await waitFor(() =>
      expect(api.addLibraryCollection).toHaveBeenCalledWith({
        kind: "folder",
        source_id: "docs",
        root: "policies",
        domains: ["sales"],
      }),
    );
    expect(await screen.findByTestId("reflib-collection-detail-5")).toBeInTheDocument();
    expect(screen.getByTestId("reflib-collection-scan")).toHaveTextContent("Scanning");
    expect(api.addLibraryDocument).not.toHaveBeenCalled();
  });

  it("adds a GitHub repository with its branch, token reference and glob", async () => {
    api.addLibraryCollection.mockResolvedValue({
      ...FOLDER,
      id: 6,
      source_kind: "github",
      source_id: null,
      root: "https://github.com/acme/policies",
      scan_status: "scanning",
      scan_report: null,
    });
    render(<LibraryPage />);
    fireEvent.click(await screen.findByTestId("reflib-add"));
    fireEvent.click(screen.getByRole("radio", { name: "GitHub repository" }));
    fireEvent.change(screen.getByTestId("reflib-add-repository"), {
      target: { value: "https://github.com/acme/policies" },
    });
    fireEvent.change(screen.getByTestId("reflib-add-ref"), { target: { value: "main" } });
    fireEvent.change(screen.getByTestId("reflib-add-token"), {
      target: { value: "${secret:GITHUB_TOKEN}" },
    });
    fireEvent.change(screen.getByTestId("reflib-add-glob"), { target: { value: "docs/**/*.md" } });
    await pickReaders();
    fireEvent.click(screen.getByTestId("reflib-add-save"));
    await waitFor(() =>
      expect(api.addLibraryCollection).toHaveBeenCalledWith({
        kind: "github",
        repository: "https://github.com/acme/policies",
        ref: "main",
        token: "${secret:GITHUB_TOKEN}",
        glob: "docs/**/*.md",
        domains: ["sales"],
      }),
    );
    expect(await screen.findByTestId("reflib-collection-detail-6")).toBeInTheDocument();
  });

  it("asks for the files source before adding a folder", async () => {
    render(<LibraryPage />);
    fireEvent.click(await screen.findByTestId("reflib-add"));
    fireEvent.click(screen.getByRole("radio", { name: "Folder" }));
    fireEvent.click(screen.getByTestId("reflib-add-save"));
    expect(
      await screen.findByText("Choose the files source the folder is read through."),
    ).toBeInTheDocument();
    expect(api.addLibraryCollection).not.toHaveBeenCalled();
  });

  it("lists each folder with its scan, and its panel shows the last scan and what it did not read", async () => {
    api.fetchCollections.mockResolvedValue({ collections: [FOLDER], defaults: DEFAULTS });
    // A rescan starts with no report of its own: the last one is read again as it goes.
    api.rescanLibraryCollection.mockResolvedValue({
      ...FOLDER,
      scan_status: "scanning",
      scan_report: null,
    });
    render(<LibraryPage />);
    const row = await screen.findByTestId("reflib-collection-5");
    expect(row).toHaveTextContent("docs/policies");
    expect(row).toHaveTextContent("docs:policies");
    expect(screen.getByTestId("reflib-scan-5")).toHaveTextContent("Scanned");
    fireEvent.click(row);
    expect(await screen.findByTestId("reflib-collection-report")).toHaveTextContent(
      "2 added, 1 re-indexed, 4 unchanged, 1 retired",
    );
    expect(screen.getByTestId("reflib-collection-skipped")).toHaveTextContent(
      "broken.docx: could not be read",
    );
    fireEvent.click(screen.getByTestId("reflib-rescan"));
    await waitFor(() => expect(api.rescanLibraryCollection).toHaveBeenCalledWith(5));
    expect(await screen.findByTestId("reflib-collection-scan")).toHaveTextContent("Scanning");
  });

  it("offers a folder's file no refresh or new version: a rescan reads it again", async () => {
    api.fetchLibrary.mockResolvedValue([MEMBER]);
    api.fetchLibraryDocument.mockResolvedValue({ ...MEMBER, passage_list: [] });
    render(<LibraryPage />, { initialEntries: ["/context/documents?document=8"] });
    expect(await screen.findByTestId("reflib-detail-8")).toBeInTheDocument();
    expect(screen.queryByTestId("reflib-refresh")).toBeNull();
    expect(screen.queryByTestId("reflib-upload-version")).toBeNull();
    expect(screen.getByTestId("reflib-remove")).toBeInTheDocument();
  });
});

// REQ-2185 (amended 2026-12-18): a document written in Provisa, in the app's code editor in
// Markdown mode with its rendered preview beside it, under its title, domains and tags.
describe("writing a document in Markdown", () => {
  const WRITTEN = {
    ...URL_DOC,
    id: 12,
    title: "Client rules",
    source_kind: "file",
    source: "Client rules.md",
    media_type: "text/markdown",
    authored: true,
  };
  const TEXT = "# Client policy\n\nA **Client** holds an account.\n";

  const pickDomain = async (testId: string, name: string) => {
    const field = screen.getByTestId(testId);
    fireEvent.click(field);
    const listbox = document.getElementById(field.getAttribute("aria-controls") ?? "");
    if (!listbox) throw new Error("Readers opened no list");
    fireEvent.click(await within(listbox).findByRole("option", { name, hidden: true }));
  };

  it("opens the code editor in Markdown mode with the rendered preview beside it", async () => {
    render(<LibraryPage />);
    fireEvent.click(await screen.findByTestId("reflib-write"));
    const dialog = await screen.findByTestId("reflib-write-dialog");
    expect(dialog).toHaveTextContent("Write a document");
    const view = editorOf("reflib-write-markdown");
    expect(languageOf(view)).toBe("markdown");
    act(() => typeInto(view, TEXT));
    const preview = screen.getByTestId("reflib-write-preview");
    expect(within(preview).getByRole("heading", { level: 1 })).toHaveTextContent("Client policy");
    expect(preview.querySelector("strong")).toHaveTextContent("Client");
    expect(screen.getByTestId("reflib-write-panes")).toContainElement(preview);
    expect(screen.getByTestId("reflib-write-tags-after-save")).toBeInTheDocument();
  });

  it("saves a new document as its Markdown with its title and domains, and keeps it open for its tags", async () => {
    api.addLibraryDocument.mockResolvedValue({ ...WRITTEN, index_status: "indexing" });
    render(<LibraryPage />);
    fireEvent.click(await screen.findByTestId("reflib-write"));
    await screen.findByTestId("reflib-write-dialog");
    fireEvent.change(screen.getByTestId("reflib-write-title"), {
      target: { value: "Client rules" },
    });
    act(() => typeInto(editorOf("reflib-write-markdown"), TEXT));
    await pickDomain("reflib-write-domains", "sales");
    fireEvent.click(screen.getByTestId("reflib-write-save"));
    await waitFor(() =>
      expect(api.addLibraryDocument).toHaveBeenCalledWith({
        markdown: TEXT,
        title: "Client rules",
        domains: ["sales"],
      }),
    );
    expect(await screen.findByTestId("reflib-write-dialog")).toHaveTextContent("Edit Client rules");
    expect(screen.queryByTestId("reflib-write-tags-after-save")).toBeNull();
    expect(screen.getByTestId("reflib-row-12")).toBeInTheDocument();
  });

  it("asks for the title and the text before saving", async () => {
    render(<LibraryPage />);
    fireEvent.click(await screen.findByTestId("reflib-write"));
    await screen.findByTestId("reflib-write-dialog");
    fireEvent.click(screen.getByTestId("reflib-write-save"));
    expect(await screen.findByText("Enter the document's title.")).toBeInTheDocument();
    fireEvent.change(screen.getByTestId("reflib-write-title"), {
      target: { value: "Client rules" },
    });
    fireEvent.click(screen.getByTestId("reflib-write-save"));
    expect(await screen.findByText("Write the document's text.")).toBeInTheDocument();
    expect(api.addLibraryDocument).not.toHaveBeenCalled();
  });

  it("edits a written document and saves only its text again", async () => {
    api.fetchLibrary.mockResolvedValue([WRITTEN, URL_DOC]);
    api.fetchLibraryDocument.mockResolvedValue({ ...WRITTEN, passage_list: [], markdown: TEXT });
    const edited = "# Client policy\n\nA Client settles.\n";
    api.saveLibraryMarkdown.mockResolvedValue({
      ...WRITTEN,
      replaced_at: "2026-12-18T10:00:00Z",
    });
    render(<LibraryPage />);
    fireEvent.click(await screen.findByTestId("reflib-row-12"));
    await screen.findByTestId("reflib-detail-12");
    expect(screen.queryByTestId("reflib-upload-version")).toBeNull();
    fireEvent.click(await screen.findByTestId("reflib-edit"));
    await screen.findByTestId("reflib-write-title");
    expect(screen.getByTestId("reflib-write-title")).toHaveValue("Client rules");
    const view = editorOf("reflib-write-markdown");
    expect(view.state.doc.toString()).toBe(TEXT);
    act(() => typeInto(view, edited));
    fireEvent.click(screen.getByTestId("reflib-write-save"));
    await waitFor(() => expect(api.saveLibraryMarkdown).toHaveBeenCalledWith(12, edited));
    expect(api.renameLibraryDocument).not.toHaveBeenCalled();
    expect(api.setLibraryDomains).not.toHaveBeenCalled();
  });

  it("offers no editing of an uploaded or fetched document", async () => {
    render(<LibraryPage />);
    fireEvent.click(await screen.findByTestId("reflib-row-3"));
    await screen.findByTestId("reflib-detail-3");
    expect(await screen.findByTestId("reflib-refresh")).toBeInTheDocument();
    expect(screen.queryByTestId("reflib-edit")).toBeNull();
  });

  it("offers Write document only to the library-editing right", async () => {
    rights.canEdit = false;
    render(<LibraryPage />);
    await screen.findByTestId("reflib-row-3");
    expect(screen.queryByTestId("reflib-write")).toBeNull();
  });
});
