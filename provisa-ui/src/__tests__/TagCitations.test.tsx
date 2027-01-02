// Copyright (c) 2026 Kenneth Stott
// Canary: 6c3d8e15-2f9a-4b70-9d41-a8e5b7c0f3d2
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// The library citations of a tag's definition and of one assignment of it: listed with where they
// point, added by picking a document then a section, removed, and confirmed when flagged. An
// assignment's are a field of its one form, saved with its reason and expiry by one assignTag.

import { describe, it, expect, vi, beforeEach } from "vitest";
import userEvent from "@testing-library/user-event";
import { fireEvent, render, screen, waitFor, within } from "../test-utils/render";
import { offeredTagsFor } from "../test-utils/offeredTags";
import i18n from "../i18n";
import { TagCitations } from "../components/TagCitations";
import { TagControl } from "../components/TagControl";
import type { LibraryCitation, Tag, TagAssignment, TagTarget } from "../types/admin";

const t = i18n.getFixedT("en");

const api = vi.hoisted(() => ({ fetchLibrary: vi.fn(), fetchLibraryDocument: vi.fn() }));
vi.mock("../api/referenceLibrary", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../api/referenceLibrary")>()),
  ...api,
}));

// A citation links to its section for a viewer who may open the Library (EntityLink).
vi.mock("../context/AuthContext", () => ({
  useAuth: () => ({ capabilities: ["glossary_read"] }),
}));

const cite = vi.fn(async (..._a: unknown[]) => ({ success: true, message: "ok" }));
const uncite = vi.fn(async (..._a: unknown[]) => ({ success: true, message: "ok" }));
const citeAssignment = vi.fn(async (..._a: unknown[]) => ({ success: true, message: "ok" }));
const unciteAssignment = vi.fn(async (..._a: unknown[]) => ({ success: true, message: "ok" }));
const assignTag = vi.fn(async (..._a: unknown[]) => ({ success: true, message: "ok" }));

let mockTags: Tag[] = [];
// The tags the server places outside the object's domains (offeredTags), per test.
const notOffered: ReadonlySet<string> = new Set();
let mockAssignments: TagAssignment[] = [];
vi.mock("../hooks/useTagQueries", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../hooks/useTagQueries")>()),
  useTags: () => ({ tags: mockTags, loading: false }),
  useTagAssignments: () => ({ tagAssignments: mockAssignments, refetch: vi.fn() }),
  useAssignTag: () => ({ assignTag }),
  useUnassignTag: () => ({ unassignTag: vi.fn() }),
  useOfferedTags: (target: TagTarget) => offeredTagsFor(mockTags, target, notOffered),
  useTagCitations: () => ({
    citeDefinition: cite,
    unciteDefinition: uncite,
    citeAssignment,
    unciteAssignment,
  }),
}));

const current: LibraryCitation = {
  documentId: 3,
  documentTitle: "Data Policy",
  documentSource: "policy.md",
  sectionHeading: "Scope",
  sectionPage: null,
  textSha256: "a",
  citedBy: "ann",
  citedAt: "2026-11-13T00:00:00",
  state: "current",
  needsReview: false,
};
const drifted: LibraryCitation = {
  ...current,
  sectionHeading: "Retention",
  state: "drifted",
  needsReview: true,
};

const tag = (over: Partial<Tag> = {}): Tag => ({
  id: "finance",
  description: "Finance domain",
  appliesTo: ["table"],
  isSystem: false,
  derived: false,
  reasonPolicy: "hidden",
  expiresPolicy: "hidden",
  paramPolicy: "none",
  copyToDerived: "never",
  sensitive: false,
  paramValues: [],
  requiresCitation: false,
  required: false,
  allowedDomains: [],
  citations: [],
  needsReview: false,
  ...over,
});

beforeEach(() => {
  cite.mockClear();
  uncite.mockClear();
  citeAssignment.mockClear();
  unciteAssignment.mockClear();
  assignTag.mockClear();
  api.fetchLibrary.mockResolvedValue([
    { id: 3, title: "Data Policy", index_status: "ready" },
    { id: 4, title: "Half indexed", index_status: "indexing" },
  ]);
  api.fetchLibraryDocument.mockResolvedValue({
    id: 3,
    passage_list: [
      {
        ordinal: 0,
        section: "Scope",
        heading_path: "Scope",
        page: 1,
        parent: null,
        continues: false,
        text: "a",
      },
      {
        ordinal: 1,
        section: "Scope",
        heading_path: "Scope",
        page: 1,
        parent: null,
        continues: false,
        text: "b",
      },
      {
        ordinal: 2,
        section: null,
        heading_path: null,
        page: 4,
        parent: null,
        continues: false,
        text: "c",
      },
    ],
  });
});

async function choose(testId: string, label: string) {
  const input = screen.getByTestId(testId);
  fireEvent.click(input);
  await waitFor(() => {
    if (!input.getAttribute("aria-controls")) throw new Error("dropdown not open");
  });
  const listbox = document.getElementById(input.getAttribute("aria-controls") as string);
  fireEvent.click(
    within(listbox as HTMLElement).getByRole("option", { name: label, hidden: true }),
  );
}

describe("TagCitations", () => {
  const props = () => ({
    onAdd: cite,
    onRemove: uncite,
    onConfirm: cite,
    testId: "cites",
  });

  it("adds a citation: a library document, then one of its sections", async () => {
    render(<TagCitations citations={[]} {...props()} />);
    await choose("cites-picker-document", "Data Policy");
    await choose("cites-picker-section", "Scope");
    fireEvent.click(screen.getByTestId("cites-picker-add"));
    await waitFor(() =>
      expect(cite).toHaveBeenCalledWith(
        { documentId: 3, sectionHeading: "Scope", sectionPage: null },
        "Data Policy",
      ),
    );
  });

  it("offers a heading held under two others once, with both its paths", async () => {
    const at = { section: "Scope", page: null, parent: null, continues: false, text: "a" };
    api.fetchLibraryDocument.mockResolvedValue({
      id: 3,
      passage_list: [
        { ...at, ordinal: 0, heading_path: "Part A > Scope" },
        { ...at, ordinal: 1, heading_path: "Part A > Scope" },
        { ...at, ordinal: 2, heading_path: "Part B > Scope" },
      ],
    });
    render(<TagCitations citations={[]} {...props()} />);
    await choose("cites-picker-document", "Data Policy");
    await choose("cites-picker-section", "Part A > Scope; Part B > Scope");
    fireEvent.click(screen.getByTestId("cites-picker-add"));
    await waitFor(() =>
      expect(cite).toHaveBeenCalledWith(
        { documentId: 3, sectionHeading: "Scope", sectionPage: null },
        "Data Policy",
      ),
    );
  });

  it("offers a page for a section with no heading, and the whole document", async () => {
    render(<TagCitations citations={[]} {...props()} />);
    await choose("cites-picker-document", "Data Policy");
    await choose("cites-picker-section", t("tagCitations.page", { page: 4 }));
    fireEvent.click(screen.getByTestId("cites-picker-add"));
    await waitFor(() =>
      expect(cite).toHaveBeenCalledWith(
        { documentId: 3, sectionHeading: null, sectionPage: 4 },
        "Data Policy",
      ),
    );
    cite.mockClear();
    await choose("cites-picker-document", "Data Policy");
    fireEvent.click(screen.getByTestId("cites-picker-add"));
    await waitFor(() =>
      expect(cite).toHaveBeenCalledWith(
        { documentId: 3, sectionHeading: null, sectionPage: null },
        "Data Policy",
      ),
    );
  });

  it("lists only documents that are ready to be cited", async () => {
    render(<TagCitations citations={[]} {...props()} />);
    const input = screen.getByTestId("cites-picker-document");
    await waitFor(() => expect(api.fetchLibrary).toHaveBeenCalled());
    fireEvent.click(input);
    await waitFor(() => {
      if (!input.getAttribute("aria-controls")) throw new Error("dropdown not open");
    });
    const listbox = document.getElementById(input.getAttribute("aria-controls") as string);
    expect(
      within(listbox as HTMLElement).queryByRole("option", { name: "Half indexed", hidden: true }),
    ).toBeNull();
  });

  it("lists a citation as a link to its section, and removes it", async () => {
    render(<TagCitations citations={[current]} {...props()} />);
    const row = screen.getByTestId("cites-row-3-h:Scope");
    expect(within(row).getByRole("link")).toHaveAttribute(
      "href",
      "/context/documents?document=3&tab=sections&at=h%3AScope",
    );
    expect(row).toHaveTextContent("Data Policy · Scope");
    expect(within(row).queryByTestId("citation-state-drifted")).toBeNull();
    expect(within(row).queryByText(t("tagCitations.confirm"))).toBeNull();
    fireEvent.click(screen.getByTestId("cites-remove-3-h:Scope"));
    await waitFor(() => expect(uncite).toHaveBeenCalledWith(current));
  });

  it("marks a drifted citation for review, and Confirm cites the same place again", async () => {
    render(<TagCitations citations={[drifted]} {...props()} />);
    const row = screen.getByTestId("cites-row-3-h:Retention");
    expect(within(row).getByTestId("citation-state-drifted")).toHaveTextContent(
      t("tagCitations.drifted"),
    );
    fireEvent.click(screen.getByTestId("cites-confirm-3-h:Retention"));
    await waitFor(() => expect(cite).toHaveBeenCalledWith(drifted));
    expect(uncite).not.toHaveBeenCalled();
  });

  it("marks a citation whose section is gone, with no link once its document is", () => {
    const broken: LibraryCitation = {
      ...current,
      documentId: null,
      state: "broken",
      needsReview: true,
    };
    render(<TagCitations citations={[broken]} {...props()} />);
    expect(screen.getByTestId("citation-state-broken")).toBeInTheDocument();
    expect(screen.queryByRole("link")).toBeNull();
  });
});

const place = (c: LibraryCitation) => ({
  documentId: c.documentId,
  sectionHeading: c.sectionHeading,
  sectionPage: c.sectionPage,
});

describe("TagControl: one form for an assignment and its citations", () => {
  const finance = (assignment: Partial<TagAssignment> = {}, over: Partial<Tag> = {}) => {
    mockTags = [tag({ citations: [current], requiresCitation: true, ...over })];
    mockAssignments = [
      { tagId: "finance", objectType: "table", tableId: 7, citations: [], ...assignment },
    ];
  };

  it("picking a tag opens one form of reason, expiry and citations, saved by one call", async () => {
    mockTags = [tag({ reasonPolicy: "required", expiresPolicy: "optional" })];
    mockAssignments = [];
    render(<TagControl objectType="table" tableId={7} />);
    fireEvent.click(screen.getByTestId("tag-picker-toggle"));
    fireEvent.click(await screen.findByTestId("tag-option-finance"));
    const form = await screen.findByTestId("tag-form-finance");
    expect(within(form).getByTestId("tag-reason-finance")).toBeInTheDocument();
    expect(within(form).getByTestId("tag-expires-finance")).toBeInTheDocument();
    expect(within(form).getByTestId("tag-citations-finance")).toBeInTheDocument();
    expect(within(form).getAllByTestId(/^tag-apply-/)).toHaveLength(1);
    fireEvent.change(screen.getByTestId("tag-reason-finance"), { target: { value: "GL feed" } });
    fireEvent.change(screen.getByTestId("tag-expires-finance"), {
      target: { value: "2027-01-31" },
    });
    await choose("tag-citations-finance-picker-document", "Data Policy");
    await choose("tag-citations-finance-picker-section", "Scope");
    fireEvent.click(screen.getByTestId("tag-citations-finance-picker-add"));
    // Picked, not yet saved: listed in the form, and no citation mutation made.
    expect(await screen.findByTestId("tag-citations-finance-row-3-h:Scope")).toBeInTheDocument();
    expect(citeAssignment).not.toHaveBeenCalled();
    fireEvent.click(screen.getByTestId("tag-apply-finance"));
    await waitFor(() => expect(assignTag).toHaveBeenCalledTimes(1));
    const [assignment, cited] = assignTag.mock.calls[0];
    expect(assignment).toMatchObject({
      tagId: "finance",
      objectType: "table",
      tableId: 7,
      reason: "GL feed",
      expiresOn: "2027-01-31",
    });
    expect(cited).toEqual([{ documentId: 3, sectionHeading: "Scope", sectionPage: null }]);
    expect(citeAssignment).not.toHaveBeenCalled();
  });

  it("opens the same form from the chip, filled from the assignment", async () => {
    finance(
      { reason: "Ledger", expiresOn: "2027-03-01", citations: [current] },
      { reasonPolicy: "optional", expiresPolicy: "optional" },
    );
    render(<TagControl objectType="table" tableId={7} />);
    fireEvent.click(screen.getByTestId("tag-pill-finance"));
    const form = await screen.findByTestId("tag-form-finance");
    expect(within(form).getByTestId("tag-reason-finance")).toHaveValue("Ledger");
    expect(within(form).getByTestId("tag-expires-finance")).toHaveValue("2027-03-01");
    expect(within(form).getByTestId("tag-citations-finance-row-3-h:Scope")).toBeInTheDocument();
    fireEvent.change(screen.getByTestId("tag-reason-finance"), { target: { value: "Ledger 2" } });
    fireEvent.click(screen.getByTestId("tag-apply-finance"));
    await waitFor(() => expect(assignTag).toHaveBeenCalledTimes(1));
    const [assignment, cited] = assignTag.mock.calls[0];
    expect(assignment).toMatchObject({ reason: "Ledger 2", expiresOn: "2027-03-01" });
    expect(cited).toEqual([place(current)]);
  });

  it("reaches the tag's defining citation at the head of the chip's form, linked to the Library", async () => {
    finance();
    render(<TagControl objectType="table" tableId={7} />);
    fireEvent.click(screen.getByTestId("tag-pill-finance"));
    const link = await screen.findByTestId("tag-definition-link-finance");
    expect(link).toHaveAttribute("href", "/context/documents?document=3&tab=sections&at=h%3AScope");
    expect(link).toHaveTextContent("Data Policy · Scope");
    expect(
      within(screen.getByTestId("tag-defined-by-finance")).getByTestId(
        "tag-definition-link-finance",
      ),
    ).toBe(link);
  });

  it("marks the citations as needed for a tag that requires one, and saves without one", async () => {
    mockTags = [tag({ requiresCitation: true })];
    mockAssignments = [];
    const { rerender } = render(<TagControl objectType="table" tableId={7} />);
    fireEvent.click(screen.getByTestId("tag-picker-toggle"));
    fireEvent.click(await screen.findByTestId("tag-option-finance"));
    expect(await screen.findByTestId("tag-citations-needed-finance")).toHaveTextContent(
      t("tagCitations.neededForCoverage"),
    );
    expect(screen.getByText(t("tagCitations.gapHelp"))).toBeInTheDocument();
    const apply = screen.getByTestId("tag-apply-finance");
    expect(apply).not.toBeDisabled();
    fireEvent.click(apply);
    await waitFor(() => expect(assignTag).toHaveBeenCalledTimes(1));
    expect(assignTag.mock.calls[0][1]).toEqual([]);
    // Saved without one, the assignment reads back as a gap.
    mockAssignments = [
      { tagId: "finance", objectType: "table", tableId: 7, citations: [], citationGap: true },
    ];
    rerender(<TagControl objectType="table" tableId={7} />);
    expect(screen.getByTestId("tag-gap-finance")).toHaveTextContent(t("tagCitations.gap"));
  });

  it("shows a gap mark on an assignment that lacks the citation its tag requires", () => {
    finance({ citationGap: true });
    render(<TagControl objectType="table" tableId={7} />);
    expect(screen.getByTestId("tag-gap-finance")).toHaveTextContent(t("tagCitations.gap"));
  });

  it("shows no gap mark when the assignment is cited", () => {
    finance({ citations: [current], citationGap: false });
    render(<TagControl objectType="table" tableId={7} />);
    expect(screen.queryByTestId("tag-gap-finance")).toBeNull();
    expect(screen.queryByTestId("tag-review-finance")).toBeNull();
  });

  it("confirms a drifted citation at once; a removed one leaves the set the form saves", async () => {
    finance({ citations: [current, drifted], needsReview: true });
    render(<TagControl objectType="table" tableId={7} />);
    expect(screen.getByTestId("tag-review-finance")).toBeInTheDocument();
    fireEvent.click(screen.getByTestId("tag-pill-finance"));
    fireEvent.click(await screen.findByTestId("tag-citations-finance-confirm-3-h:Retention"));
    await waitFor(() => expect(citeAssignment).toHaveBeenCalledTimes(1));
    const [assignment, confirmed] = citeAssignment.mock.calls[0];
    expect(assignment).toMatchObject({ tagId: "finance", objectType: "table", tableId: 7 });
    expect(confirmed).toMatchObject({ sectionHeading: "Retention" });
    await waitFor(() =>
      expect(screen.queryByTestId("tag-citations-finance-confirm-3-h:Retention")).toBeNull(),
    );
    fireEvent.click(screen.getByTestId("tag-citations-finance-remove-3-h:Scope"));
    expect(screen.queryByTestId("tag-citations-finance-row-3-h:Scope")).toBeNull();
    expect(unciteAssignment).not.toHaveBeenCalled();
    fireEvent.click(screen.getByTestId("tag-apply-finance"));
    await waitFor(() => expect(assignTag).toHaveBeenCalledTimes(1));
    expect(assignTag.mock.calls[0][1]).toEqual([place(drifted)]);
  });

  it("cancel closes the chip's form and saves nothing", async () => {
    finance({ citations: [current] });
    render(<TagControl objectType="table" tableId={7} />);
    fireEvent.click(screen.getByTestId("tag-pill-finance"));
    fireEvent.click(await screen.findByTestId("tag-citations-finance-remove-3-h:Scope"));
    fireEvent.click(screen.getByTestId("tag-cancel-finance"));
    await waitFor(() => expect(screen.queryByTestId("tag-form-finance")).toBeNull());
    expect(assignTag).not.toHaveBeenCalled();
  });

  it("reads the same form, with no inputs, on a read only control", async () => {
    finance(
      { reason: "Ledger", citations: [drifted], needsReview: true },
      { reasonPolicy: "optional", expiresPolicy: "optional" },
    );
    render(<TagControl objectType="table" tableId={7} readOnly />);
    fireEvent.click(screen.getByTestId("tag-pill-finance"));
    const form = await screen.findByTestId("tag-form-finance");
    expect(within(form).getByTestId("tag-definition-link-finance")).toBeInTheDocument();
    expect(within(form).getByText("Ledger")).toBeInTheDocument();
    expect(within(form).getByTestId("tag-citations-finance-row-3-h:Retention")).toBeInTheDocument();
    expect(form.querySelectorAll("input, textarea, select, button")).toHaveLength(0);
    expect(screen.queryByTestId("tag-apply-finance")).toBeNull();
    expect(screen.queryByTestId("tag-citations-finance-confirm-3-h:Retention")).toBeNull();
    expect(screen.queryByTestId("tag-citations-finance-picker-add")).toBeNull();
  });

  // A pick is a mouse press then a click (a real pointer, not fireEvent.click alone): the popover
  // the form sits in closes on a press outside it, so a pick in a dropdown drawn in a portal closed
  // the form, and nothing it cited was saved.
  async function pickWithPointer(
    user: ReturnType<typeof userEvent.setup>,
    testId: string,
    label: string,
  ) {
    const input = screen.getByTestId(testId);
    await user.click(input);
    const listbox = document.getElementById(input.getAttribute("aria-controls") as string);
    await user.click(
      within(listbox as HTMLElement).getByRole("option", { name: label, hidden: true }),
    );
    // The popover holding the form is still open: its opener says so.
    const popover = screen.getByTestId("tag-form-finance").closest(".mantine-Popover-dropdown");
    const opener = document.querySelector(`[aria-controls="${popover?.id}"]`);
    expect(opener).toHaveAttribute("aria-expanded", "true");
  }

  it("cites a whole document and a section from a column's new tag, picked with a pointer", async () => {
    const user = userEvent.setup();
    mockTags = [tag({ appliesTo: ["column"] })];
    mockAssignments = [];
    render(<TagControl objectType="column" tableId={7} columnName="email" />);
    await user.click(screen.getByTestId("tag-picker-toggle"));
    await user.click(await screen.findByTestId("tag-option-finance"));
    await screen.findByTestId("tag-form-finance");
    await pickWithPointer(user, "tag-citations-finance-picker-document", "Data Policy");
    await user.click(screen.getByTestId("tag-citations-finance-picker-add"));
    await pickWithPointer(user, "tag-citations-finance-picker-document", "Data Policy");
    await pickWithPointer(user, "tag-citations-finance-picker-section", "Scope");
    await user.click(screen.getByTestId("tag-citations-finance-picker-add"));
    await user.click(screen.getByTestId("tag-apply-finance"));
    await waitFor(() => expect(assignTag).toHaveBeenCalledTimes(1));
    const [assignment, cited] = assignTag.mock.calls[0];
    expect(assignment).toMatchObject({
      tagId: "finance",
      objectType: "column",
      tableId: 7,
      columnName: "email",
    });
    expect(cited).toEqual([
      { documentId: 3, sectionHeading: null, sectionPage: null },
      { documentId: 3, sectionHeading: "Scope", sectionPage: null },
    ]);
  });

  // The form's popover is bounded to the window and scrolls inside (REQ-2277), so a dropdown drawn
  // in place inside it is positioned fixed: the popover's overflow cannot clip it, and it flips and
  // sizes to the window itself.
  it("a citation dropdown inside the bounded popover is fixed-positioned and not clipped by it", async () => {
    const user = userEvent.setup();
    mockTags = [tag({ appliesTo: ["column"] })];
    mockAssignments = [
      { tagId: "finance", objectType: "column", tableId: 7, columnName: "email", citations: [] },
    ];
    render(<TagControl objectType="column" tableId={7} columnName="email" />);
    await user.click(screen.getByTestId("tag-pill-finance"));
    const form = await screen.findByTestId("tag-form-finance");
    const popover = form.closest<HTMLElement>(".mantine-Popover-dropdown");
    expect(popover!.style.overflowY).toBe("auto");
    const input = screen.getByTestId("tag-citations-finance-picker-document");
    await user.click(input);
    const listbox = document.getElementById(input.getAttribute("aria-controls") as string);
    // A Combobox dropdown is itself a Popover dropdown, drawn in place inside the form's.
    const dropdown = listbox!.closest<HTMLElement>(".mantine-Popover-dropdown");
    expect(dropdown).not.toBe(popover);
    expect(popover!.contains(dropdown)).toBe(true);
    expect(dropdown).toHaveAttribute("data-fixed");
  });

  it("cites a document from a column tag's chip, picked with a pointer", async () => {
    const user = userEvent.setup();
    mockTags = [tag({ appliesTo: ["column"] })];
    mockAssignments = [
      { tagId: "finance", objectType: "column", tableId: 7, columnName: "email", citations: [] },
    ];
    render(<TagControl objectType="column" tableId={7} columnName="email" />);
    await user.click(screen.getByTestId("tag-pill-finance"));
    await screen.findByTestId("tag-form-finance");
    await pickWithPointer(user, "tag-citations-finance-picker-document", "Data Policy");
    await user.click(screen.getByTestId("tag-citations-finance-picker-add"));
    await user.click(screen.getByTestId("tag-apply-finance"));
    await waitFor(() => expect(assignTag).toHaveBeenCalledTimes(1));
    expect(assignTag.mock.calls[0][1]).toEqual([
      { documentId: 3, sectionHeading: null, sectionPage: null },
    ]);
  });
});
