// Copyright (c) 2026 Kenneth Stott
// Canary: 5c788fce-2647-4ddd-b4ec-64c83aa7e0ae
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2185 (amended 2026-12-18): a document is written in Provisa in the code editor in Markdown
// mode beside its rendered preview, edited there again, and duplicated as a new written document
// from its Markdown. Only the library-editing right writes one. (Amended 2026-12-19.) A folder's
// Markdown file on a mount Provisa writes to is edited in the same editor and saved with the stamp
// it was opened at; one that is not says why, and a save refused for a conflict says so.

import { describe, it, expect, vi, beforeEach } from "vitest";
import { act, fireEvent, render, screen, waitFor, within } from "../test-utils/render";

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
  fetchLibraryMarkdown: vi.fn(),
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
const opened = (markdown: string, stamp: string | null) => ({
  editable: true,
  reason: null,
  markdown,
  stamp,
});
beforeEach(() => {
  Object.values(api).forEach((fn) => fn.mockReset());
  navDomains.reset();
  rights.canEdit = true;
  api.fetchWritableDomains.mockResolvedValue({ domains: ["sales", "finance"], whole_org: true });
  api.fetchCitedBy.mockResolvedValue({ terms: [], drifted: 0, tags: [], tag_assignments: [] });
  api.fetchLibrary.mockResolvedValue([URL_DOC]);
  api.fetchCollections.mockResolvedValue({ collections: [], defaults: DEFAULTS });
  api.fetchLibraryDocument.mockResolvedValue({ ...URL_DOC, passage_list: [] });
});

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
    api.fetchLibraryMarkdown.mockResolvedValue(opened(TEXT, null));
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
    await waitFor(() => expect(api.saveLibraryMarkdown).toHaveBeenCalledWith(12, edited, null));
    expect(api.renameLibraryDocument).not.toHaveBeenCalled();
    expect(api.setLibraryDomains).not.toHaveBeenCalled();
  });

  it("duplicates a written document as a new one from its Markdown", async () => {
    api.fetchLibrary.mockResolvedValue([WRITTEN, URL_DOC]);
    api.fetchLibraryDocument.mockResolvedValue({ ...WRITTEN, passage_list: [], markdown: TEXT });
    api.fetchLibraryMarkdown.mockResolvedValue(opened(TEXT, null));
    api.addLibraryDocument.mockResolvedValue({
      ...WRITTEN,
      id: 13,
      title: "Client rules-copy",
      index_status: "indexing",
    });
    render(<LibraryPage />);
    fireEvent.click(await screen.findByTestId("reflib-row-12"));
    await screen.findByTestId("reflib-detail-12");
    fireEvent.click(await screen.findByTestId("reflib-duplicate"));
    const dialog = await screen.findByTestId("reflib-write-dialog");
    expect(dialog).toHaveTextContent("Write a document");
    await waitFor(() =>
      expect(screen.getByTestId("reflib-write-title")).toHaveValue("Client rules-copy"),
    );
    expect(editorOf("reflib-write-markdown").state.doc.toString()).toBe(TEXT);
    fireEvent.click(screen.getByTestId("reflib-write-save"));
    await waitFor(() =>
      expect(api.addLibraryDocument).toHaveBeenCalledWith({
        markdown: TEXT,
        title: "Client rules-copy",
        domains: WRITTEN.domains,
      }),
    );
    expect(api.saveLibraryMarkdown).not.toHaveBeenCalled();
    expect(await screen.findByTestId("reflib-row-13")).toBeInTheDocument();
    expect(screen.getByTestId("reflib-row-12")).toBeInTheDocument();
  });

  it("offers no editing of an uploaded or fetched document", async () => {
    render(<LibraryPage />);
    fireEvent.click(await screen.findByTestId("reflib-row-3"));
    await screen.findByTestId("reflib-detail-3");
    expect(await screen.findByTestId("reflib-refresh")).toBeInTheDocument();
    expect(screen.queryByTestId("reflib-edit")).toBeNull();
    expect(screen.queryByTestId("reflib-duplicate")).toBeNull();
  });

  it("offers Write document only to the library-editing right", async () => {
    rights.canEdit = false;
    render(<LibraryPage />);
    await screen.findByTestId("reflib-row-3");
    expect(screen.queryByTestId("reflib-write")).toBeNull();
  });
});

describe("editing a folder's Markdown file on its mount", () => {
  const ON_MOUNT = {
    ...URL_DOC,
    id: 20,
    title: "Client policy",
    source_kind: "folder",
    source: "s3://bucket/docs/policy.md",
    media_type: "text/markdown",
    collection_id: 5,
    member_path: "policy.md",
  };
  const TEXT = "# Client policy\n\nA Client holds an account.\n";
  const detailOf = (editable: boolean, reason: string | null) => ({
    ...ON_MOUNT,
    passage_list: [],
    markdown: null,
    editable,
    read_only_reason: reason,
  });

  beforeEach(() => {
    api.fetchLibrary.mockResolvedValue([ON_MOUNT, URL_DOC]);
  });

  it("opens the file as its mount holds it and saves it with the stamp it was opened at", async () => {
    api.fetchLibraryDocument.mockResolvedValue(detailOf(true, null));
    api.fetchLibraryMarkdown.mockResolvedValue(opened(TEXT, "s1"));
    api.saveLibraryMarkdown
      .mockResolvedValueOnce({ ...ON_MOUNT, stamp: "s2" })
      .mockResolvedValueOnce({ ...ON_MOUNT, stamp: "s3" });
    render(<LibraryPage />);
    fireEvent.click(await screen.findByTestId("reflib-row-20"));
    await screen.findByTestId("reflib-detail-20");
    expect(screen.queryByTestId("reflib-read-only-reason")).toBeNull();
    expect(screen.queryByTestId("reflib-upload-version")).toBeNull();
    expect(screen.queryByTestId("reflib-duplicate")).toBeNull();
    fireEvent.click(await screen.findByTestId("reflib-edit"));
    await screen.findByTestId("reflib-write-title");
    expect(screen.getByTestId("reflib-write-dialog")).toHaveTextContent("Edit Client policy");
    const view = editorOf("reflib-write-markdown");
    expect(view.state.doc.toString()).toBe(TEXT);
    const first = "# Client policy\n\nA Client settles.\n";
    act(() => typeInto(view, first));
    fireEvent.click(screen.getByTestId("reflib-write-save"));
    await waitFor(() => expect(api.saveLibraryMarkdown).toHaveBeenCalledWith(20, first, "s1"));
    const second = "# Client policy\n\nA Client settles daily.\n";
    act(() => typeInto(view, second));
    fireEvent.click(screen.getByTestId("reflib-write-save"));
    await waitFor(() => expect(api.saveLibraryMarkdown).toHaveBeenLastCalledWith(20, second, "s2"));
  });

  it("shows why a file on a read-only mount is not edited, and offers no editor", async () => {
    const reason = "onedrive:// is read with a read-only sign-in: its files are not written back";
    api.fetchLibraryDocument.mockResolvedValue(detailOf(false, reason));
    render(<LibraryPage />);
    fireEvent.click(await screen.findByTestId("reflib-row-20"));
    expect(await screen.findByTestId("reflib-read-only-reason")).toHaveTextContent(reason);
    expect(screen.queryByTestId("reflib-edit")).toBeNull();
  });

  it("says a save refused because the file changed at its source, and keeps the edit", async () => {
    api.fetchLibraryDocument.mockResolvedValue(detailOf(true, null));
    api.fetchLibraryMarkdown.mockResolvedValue(opened(TEXT, "s1"));
    const conflict =
      "s3://bucket/docs/policy.md changed at its source since it was opened for editing; it was " +
      "not overwritten: open it again to edit what it holds now";
    api.saveLibraryMarkdown.mockRejectedValue(new Error(conflict));
    render(<LibraryPage />);
    fireEvent.click(await screen.findByTestId("reflib-row-20"));
    fireEvent.click(await screen.findByTestId("reflib-edit"));
    await screen.findByTestId("reflib-write-title");
    const view = editorOf("reflib-write-markdown");
    const edited = "# Client policy\n\nMine.\n";
    act(() => typeInto(view, edited));
    fireEvent.click(screen.getByTestId("reflib-write-save"));
    expect(await screen.findByText(conflict)).toBeInTheDocument();
    expect(view.state.doc.toString()).toBe(edited);
  });
});
