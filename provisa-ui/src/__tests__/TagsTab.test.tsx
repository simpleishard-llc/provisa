// Copyright (c) 2026 Kenneth Stott
// Canary: 31f1e910-3f8b-4916-8d26-02bfea36ed33
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

import { describe, it, expect, vi, beforeEach } from "vitest";
import { render, screen, fireEvent, waitFor, within } from "../test-utils/render";
import i18n from "../i18n";
import { TagsTab } from "../components/admin/TagsTab";
import type { TagFields } from "../hooks/useTagQueries";
import type { Tag, TagAssignment } from "../types/admin";
import { expectFilterFindsEveryCell } from "../test-utils/listFilter";

const t = i18n.getFixedT("en");
// The tag id is required (REQ-1968): its label carries the required marker after its text.
const idInput = () => screen.getByLabelText(new RegExp(`^${t("tagsTab.idLabel")}`));

const upsertSpy = vi.fn(async (_fields: TagFields) => ({ success: true, message: "ok" }));
const updateSpy = vi.fn(async (_fields: TagFields) => ({ success: true, message: "ok" }));
const deleteSpy = vi.fn(async () => ({ success: true, message: "ok" }));
const upsertValueSpy = vi.fn(async () => ({ success: true, message: "ok" }));
const deleteValueSpy = vi.fn(async () => ({ success: true, message: "ok" }));
const citeSpy = vi.fn(async (..._a: unknown[]) => ({ success: true, message: "ok" }));
const unciteSpy = vi.fn(async (..._a: unknown[]) => ({ success: true, message: "ok" }));

let mockTags: Tag[] = [];
let mockAssignments: TagAssignment[] = [];

// Spread the real module: vmThreads + fileParallelism:false share one module registry, so a
// replace-everything factory here leaks into other files (see ScheduledTasks.test.tsx).
// A citation links to its section for a viewer who may open the Library (EntityLink).
vi.mock("../context/AuthContext", () => ({
  useAuth: () => ({ capabilities: ["glossary_read"] }),
}));
vi.mock("../hooks/useTagQueries", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../hooks/useAdminQueries")>()),
  useTags: () => ({ tags: mockTags, loading: false, refetch: vi.fn() }),
  useTagAssignments: () => ({ tagAssignments: mockAssignments, loading: false }),
  useSaveTag: () => ({ createTag: upsertSpy, updateTag: updateSpy, loading: false }),
  useDeleteTag: () => ({ deleteTag: deleteSpy, loading: false }),
  useUpsertTagParamValue: () => ({ upsertTagParamValue: upsertValueSpy, loading: false }),
  useDeleteTagParamValue: () => ({ deleteTagParamValue: deleteValueSpy, loading: false }),
  useTagCitations: () => ({
    citeDefinition: citeSpy,
    unciteDefinition: unciteSpy,
    citeAssignment: vi.fn(),
    unciteAssignment: vi.fn(),
  }),
}));

vi.mock("../hooks/useAdminQueries", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../hooks/useAdminQueries")>()),
  useDomains: () => ({
    domains: [{ id: "sales" }, { id: "finance" }],
    loading: false,
    error: undefined,
    refetch: vi.fn(),
  }),
}));

vi.mock("../api/referenceLibrary", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../api/referenceLibrary")>()),
  fetchLibrary: vi.fn(async () => [{ id: 3, title: "Data Policy", index_status: "ready" }]),
  fetchLibraryDocument: vi.fn(async () => ({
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
    ],
  })),
}));

// REQ-1159: a command output column's row links its command, as the viewer's rights allow.
vi.mock("../context/AuthContext", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../context/AuthContext")>()),
  useAuth: () => ({ capabilities: ["table_registration"] }),
}));

// REQ-1159: the commands whose output columns the command-column scope tags.
vi.mock("../api/actions", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../api/actions")>()),
  fetchActions: vi.fn(async () => ({
    functions: [
      {
        name: "lookup",
        outputColumns: [
          { name: "ssn", type: "varchar" },
          { name: "region", type: "varchar" },
        ],
      },
    ],
    webhooks: [],
  })),
}));

const SYSTEM_TAG: Tag = {
  id: "pii",
  description: "Personally identifiable",
  appliesTo: ["column", "table"],
  isSystem: true,
  derived: false,
  reasonPolicy: "optional",
  expiresPolicy: "optional",
  paramPolicy: "none",
  copyToDerived: "never",
  sensitive: false,
  requiresCitation: false,
  required: false,
  allowedDomains: [],
  citations: [],
  needsReview: false,
  paramValues: [],
};
const USER_TAG: Tag = {
  id: "finance",
  description: "Finance domain",
  appliesTo: ["source", "table"],
  isSystem: false,
  derived: false,
  reasonPolicy: "required",
  expiresPolicy: "hidden",
  paramPolicy: "none",
  copyToDerived: "never",
  sensitive: false,
  requiresCitation: false,
  required: false,
  allowedDomains: [],
  citations: [],
  needsReview: false,
  paramValues: [],
};
// REQ-1443: computed off each table's own registration, so it carries no stored assignments.
const DERIVED_TAG: Tag = {
  id: "data_quality",
  description: "Lands data-quality scan outcomes",
  appliesTo: ["table"],
  isSystem: true,
  derived: true,
  reasonPolicy: "hidden",
  expiresPolicy: "hidden",
  paramPolicy: "none",
  copyToDerived: "never",
  sensitive: false,
  requiresCitation: false,
  required: false,
  allowedDomains: [],
  citations: [],
  needsReview: false,
  paramValues: [],
};
// REQ-1467: a system tag whose definition is fixed but whose value list the maintainer owns.
const ENTITY_TAG: Tag = {
  id: "entity",
  description: "Names the entity type this column holds",
  appliesTo: ["column"],
  isSystem: true,
  derived: false,
  reasonPolicy: "hidden",
  expiresPolicy: "hidden",
  paramPolicy: "required",
  copyToDerived: "never",
  sensitive: false,
  requiresCitation: false,
  required: false,
  allowedDomains: [],
  citations: [],
  needsReview: false,
  paramValues: [
    { value: "customer", description: "A buying party" },
    { value: "vendor", description: "" },
  ],
};
const COMMAND_TAG: Tag = {
  id: "audit",
  description: "Audited command",
  appliesTo: ["command"],
  isSystem: false,
  derived: false,
  reasonPolicy: "optional",
  expiresPolicy: "optional",
  paramPolicy: "none",
  copyToDerived: "never",
  sensitive: false,
  requiresCitation: false,
  required: false,
  allowedDomains: [],
  citations: [],
  needsReview: false,
  paramValues: [],
};

// Mantine Select in jsdom: floating-ui hides the detached dropdown (all rects are 0),
// so visible-only role queries miss the options. Scope by the input's aria-controls
// listbox and query with hidden: true.
async function pickPolicy(testid: string, label: string) {
  const input = screen.getByTestId(testid);
  fireEvent.click(input);
  await waitFor(() => {
    if (!input.getAttribute("aria-controls")) throw new Error("dropdown not open");
  });
  const listbox = document.getElementById(input.getAttribute("aria-controls") as string);
  fireEvent.click(
    within(listbox as HTMLElement).getByRole("option", { name: label, hidden: true }),
  );
}

// The Allowed Domains field's MultiSelect: its options are in the listbox its input names.
function pickDomain(id: string) {
  const input = within(screen.getByTestId("tags-allowed-domains")).getByRole("combobox");
  fireEvent.click(input);
  const listbox = document.getElementById(input.getAttribute("aria-controls") as string);
  const option = [...(listbox as HTMLElement).querySelectorAll("*")].find(
    (el) => el.textContent === id,
  );
  if (!option) throw new Error(`domain ${id} not offered`);
  fireEvent.click(option);
}

// REQ-2277: a row opens the tag's panel; its Edit is in the panel's head.
function openEdit(id: string) {
  fireEvent.click(screen.getByTestId(`tags-row-${id}`));
  fireEvent.click(screen.getByTestId(`tags-edit-${id}`));
}

// The panel's Delete asks in its confirmation dialog first.
function deleteFromPanel(id: string) {
  fireEvent.click(screen.getByTestId(`tags-row-${id}`));
  fireEvent.click(screen.getByTestId(`tags-delete-${id}`));
}
const confirmDelete = async (id: string) =>
  fireEvent.click(await screen.findByTestId(`tags-delete-${id}-confirm-dialog-confirm`));

describe("TagsTab", () => {
  beforeEach(() => {
    upsertSpy.mockClear();
    updateSpy.mockClear();
    deleteSpy.mockClear();
    upsertValueSpy.mockClear();
    deleteValueSpy.mockClear();
    mockTags = [USER_TAG, SYSTEM_TAG, COMMAND_TAG, DERIVED_TAG, ENTITY_TAG];
    mockAssignments = [
      { tagId: "pii", objectType: "column", tableId: 1, columnName: "ssn" },
      { tagId: "pii", objectType: "column", tableId: 1, columnName: "email" },
      { tagId: "finance", objectType: "source", sourceId: "erp" },
    ];
  });

  it("opens on a linked tag: its scope, found and marked", () => {
    render(<TagsTab title="Tags" />, { initialEntries: ["/admin/tags?tag=audit"] });
    const row = screen.getByTestId("tags-row-audit");
    expect(row.className).toContain("row-selected");
    expect(screen.getAllByTestId(/^tags-row-/)).toHaveLength(1);
  });

  it("finds tags matching every word of the search, or either side of or", () => {
    render(<TagsTab title="Tags" />);
    fireEvent.click(screen.getByTestId("tags-scope-table"));
    fireEvent.change(screen.getByTestId("filter-input"), { target: { value: "pii or finance" } });
    expect(screen.getAllByTestId(/^tags-row-/).map((r) => r.getAttribute("data-testid"))).toEqual([
      "tags-row-pii",
      "tags-row-finance",
    ]);
  });

  it("finds each tag by every text its row shows", async () => {
    mockTags = [
      USER_TAG,
      { ...SYSTEM_TAG, required: true, requiresCitation: true, needsReview: true },
      DERIVED_TAG,
    ];
    render(<TagsTab title="Tags" />);
    fireEvent.click(screen.getByTestId("tags-scope-table"));
    await expectFilterFindsEveryCell(screen.getByTestId("filter-input"), () =>
      screen.getByTestId("tags-list"),
    );
  });

  it("says nothing matches when the search empties the list", () => {
    render(<TagsTab title="Tags" />);
    fireEvent.change(screen.getByTestId("filter-input"), { target: { value: "no-such-tag" } });
    expect(screen.getByTestId("tags-empty")).toHaveTextContent("No tags match the filter");
  });

  it("filters the registry by the selected scope and counts assignments", () => {
    render(<TagsTab title="Tags" />);
    // Default scope is "source": only the user tag applies.
    expect(screen.getByTestId("tags-row-finance")).toBeTruthy();
    expect(screen.queryByTestId("tags-row-pii")).toBeNull();
    expect(within(screen.getByTestId("tags-row-finance")).getByText("1")).toBeTruthy();

    // Switch to "table": both tags apply, system tag sorts first.
    fireEvent.click(screen.getByTestId("tags-scope-table"));
    const rows = screen.getAllByTestId(/^tags-row-/);
    // Derived tags are code-defined like system ones, so they sort with them, ahead of user tags.
    expect(rows.map((r) => r.getAttribute("data-testid"))).toEqual([
      "tags-row-data_quality",
      "tags-row-pii",
      "tags-row-finance",
    ]);
    expect(within(screen.getByTestId("tags-row-pii")).getByText("2")).toBeTruthy();

    // "relationship": neither applies.
    fireEvent.click(screen.getByTestId("tags-scope-relationship"));
    expect(screen.queryAllByTestId(/^tags-row-/)).toHaveLength(0);
    expect(screen.getByText(t("tagsTab.empty"))).toBeTruthy();

    // "command" segment exists; only the command-scoped tag applies.
    fireEvent.click(screen.getByTestId("tags-scope-command"));
    const cmdRows = screen.getAllByTestId(/^tags-row-/);
    expect(cmdRows.map((r) => r.getAttribute("data-testid"))).toEqual(["tags-row-audit"]);
  });

  it("tags each command output column under the command-column scope (REQ-1159)", async () => {
    render(<TagsTab title="Tags" />);
    expect(screen.queryByTestId("command-column-tags")).toBeNull();
    fireEvent.click(screen.getByTestId("tags-scope-command_column"));
    expect(await screen.findByTestId("tag-control-command_column-lookup-ssn")).toBeTruthy();
    expect(screen.getByTestId("tag-control-command_column-lookup-region")).toBeTruthy();
  });

  it("shows a lock instead of edit/delete actions for a system tag", () => {
    render(<TagsTab title="Tags" />);
    fireEvent.click(screen.getByTestId("tags-scope-table"));
    fireEvent.click(screen.getByTestId("tags-row-pii"));
    const panel = screen.getByTestId("tags-detail-pii");
    expect(screen.queryByTestId("tags-delete-pii")).toBeNull();
    expect(screen.queryByTestId("tags-edit-pii")).toBeNull();
    expect(screen.getByLabelText(t("tagsTab.systemTag"))).toBeTruthy();
    expect(panel).toBeInTheDocument();
    // The user tag's panel keeps its delete action.
    fireEvent.click(screen.getByTestId("tags-row-finance"));
    expect(screen.getByTestId("tags-delete-finance")).toBeTruthy();
  });

  it("marks a derived tag rather than counting assignments it can never have", () => {
    render(<TagsTab title="Tags" />);
    fireEvent.click(screen.getByTestId("tags-scope-table"));
    const row = screen.getByTestId("tags-row-data_quality");
    expect(within(row).getByText(t("tagsTab.derivedTag"))).toBeTruthy();
    // A "0" here would read as an unused tag, when the tag may hold on every table in the estate.
    expect(within(row).queryByText("0")).toBeNull();
    fireEvent.click(row);
    expect(screen.getByLabelText(t("tagsTab.derivedTagHelp"))).toBeTruthy();
  });

  it("creates a tag through upsertTag with id, description and appliesTo", async () => {
    render(<TagsTab title="Tags" />);
    fireEvent.click(screen.getByTestId("tags-create-button"));
    fireEvent.change(idInput(), {
      target: { value: "gdpr" },
    });
    fireEvent.change(screen.getByLabelText(t("tagsTab.descriptionLabel")), {
      target: { value: "GDPR relevant" },
    });
    // "source" is preselected from the active scope; add "column".
    fireEvent.click(screen.getByRole("checkbox", { name: t("tagsTab.scope_column") }));
    fireEvent.click(screen.getByTestId("tags-save"));
    await waitFor(() =>
      expect(upsertSpy).toHaveBeenCalledWith({
        id: "gdpr",
        description: "GDPR relevant",
        appliesTo: ["source", "column"],
        reasonPolicy: "optional",
        expiresPolicy: "optional",
        paramPolicy: "none",
        requiresCitation: false,
        required: false,
        citations: [],
        allowedDomains: [],
        copyToDerived: "never",
        sensitive: false,
      }),
    );
  });

  // REQ-1375: a tag of the org's own may be made for domains, as technical is.
  it("creates a tag for domains from the Domain tab, and lists it there", async () => {
    mockTags = [...mockTags, { ...USER_TAG, id: "restricted", appliesTo: ["domain"] }];
    render(<TagsTab title="Tags" />);
    fireEvent.click(screen.getByTestId("tags-scope-domain"));
    expect(screen.getByTestId("tags-row-restricted")).toHaveTextContent("Domain");
    expect(screen.queryByTestId("tags-row-finance")).toBeNull();
    fireEvent.click(screen.getByTestId("tags-create-button"));
    fireEvent.change(idInput(), { target: { value: "audited" } });
    expect(screen.getByRole("checkbox", { name: "Domain" })).toBeChecked();
    fireEvent.click(screen.getByTestId("tags-save"));
    await waitFor(() => expect(upsertSpy).toHaveBeenCalledTimes(1));
    expect(upsertSpy.mock.calls[0][0]).toMatchObject({
      id: "audited",
      description: "",
      appliesTo: ["domain"],
    });
  });

  // REQ-1968: Save is never disabled by a missing id; pressing it marks the id and saves nothing.
  it("marks a missing id when Save is pressed, and saves nothing", async () => {
    render(<TagsTab title="Tags" />);
    fireEvent.click(screen.getByTestId("tags-create-button"));
    const save = screen.getByTestId("tags-save");
    expect(save).toBeEnabled();
    fireEvent.click(save);
    expect(upsertSpy).not.toHaveBeenCalled();
    expect(idInput()).toHaveAttribute("aria-invalid", "true");
  });

  it("saves an edited tag through updateTag, never a create", async () => {
    render(<TagsTab title="Tags" />);
    openEdit("finance");
    fireEvent.click(screen.getByTestId("tags-save"));
    await waitFor(() => expect(updateSpy).toHaveBeenCalledTimes(1));
    expect(updateSpy.mock.calls[0][0].id).toBe("finance");
    expect(upsertSpy).not.toHaveBeenCalled();
  });

  describe("required", () => {
    const edit = openEdit;

    it("shows the Required switch off for a new tag", () => {
      render(<TagsTab title="Tags" />);
      fireEvent.click(screen.getByTestId("tags-create-button"));
      expect((screen.getByTestId("tags-required") as HTMLInputElement).checked).toBe(false);
    });

    it("sends required: true when the switch is on and the tag is saved", async () => {
      render(<TagsTab title="Tags" />);
      fireEvent.click(screen.getByTestId("tags-create-button"));
      fireEvent.change(idInput(), {
        target: { value: "owner" },
      });
      fireEvent.click(screen.getByTestId("tags-required"));
      fireEvent.click(screen.getByTestId("tags-save"));
      await waitFor(() => expect(upsertSpy).toHaveBeenCalledTimes(1));
      expect(upsertSpy.mock.calls[0][0].required).toBe(true);
    });

    it("shows the switch on when editing a required tag", () => {
      mockTags = [{ ...USER_TAG, required: true }];
      render(<TagsTab title="Tags" />);
      edit("finance");
      expect((screen.getByTestId("tags-required") as HTMLInputElement).checked).toBe(true);
    });

    it("shows the Required badge only on required tags", () => {
      mockTags = [USER_TAG, { ...USER_TAG, id: "steward", required: true }];
      render(<TagsTab title="Tags" />);
      expect(
        within(screen.getByTestId("tags-row-steward")).getByTestId("tags-required-badge"),
      ).toBeTruthy();
      expect(
        within(screen.getByTestId("tags-row-finance")).queryByTestId("tags-required-badge"),
      ).toBeNull();
    });
  });

  describe("allowed domains", () => {
    const edit = openEdit;

    it("saves the domains picked with the tag", async () => {
      render(<TagsTab title="Tags" />);
      fireEvent.click(screen.getByTestId("tags-create-button"));
      fireEvent.change(idInput(), {
        target: { value: "gdpr" },
      });
      pickDomain("sales");
      pickDomain("finance");
      fireEvent.click(screen.getByTestId("tags-save"));
      await waitFor(() => expect(upsertSpy).toHaveBeenCalledTimes(1));
      expect(upsertSpy.mock.calls[0][0].allowedDomains).toEqual(["sales", "finance"]);
    });

    it("says that none selected means all domains", () => {
      render(<TagsTab title="Tags" />);
      fireEvent.click(screen.getByTestId("tags-create-button"));
      expect(
        within(screen.getByTestId("tags-allowed-domains")).getByText(
          t("sourceFormFieldsExtended.allowedDomainsHint"),
        ),
      ).toBeInTheDocument();
    });

    it("reads back a tag's domains when it is edited, and saves them as they are", async () => {
      mockTags = [{ ...USER_TAG, allowedDomains: ["finance"] }];
      render(<TagsTab title="Tags" />);
      edit("finance");
      const field = screen.getByTestId("tags-allowed-domains");
      expect(within(field).getByText("finance")).toBeInTheDocument();
      fireEvent.click(screen.getByTestId("tags-save"));
      await waitFor(() => expect(updateSpy).toHaveBeenCalledTimes(1));
      expect(updateSpy.mock.calls[0][0].allowedDomains).toEqual(["finance"]);
    });

    it("lists the assignments a narrowing save left outside the domains", async () => {
      mockTags = [{ ...USER_TAG, allowedDomains: ["sales", "finance"] }];
      updateSpy.mockResolvedValueOnce({
        success: true,
        message: "ok",
        params: {
          tag: "finance",
          outside: [
            {
              tagId: "finance",
              objectType: "source",
              objectKey: "source:erp",
              domains: ["finance"],
            },
          ],
        },
      } as never);
      render(<TagsTab title="Tags" />);
      edit("finance");
      fireEvent.click(screen.getByTestId("tags-save"));
      const listed = await screen.findByTestId("tags-outside-assignments");
      expect(within(listed).getByText(t("tagsTab.outsideTitle"))).toBeInTheDocument();
      expect(
        within(listed).getByText(
          t("tagsTab.outsideItem", {
            kind: t("tagsTab.scope_source"),
            name: "erp",
            domains: "finance",
          }),
        ),
      ).toBeInTheDocument();
    });

    it("lists nothing after a save that leaves every assignment inside", async () => {
      render(<TagsTab title="Tags" />);
      edit("finance");
      fireEvent.click(screen.getByTestId("tags-save"));
      await waitFor(() => expect(updateSpy).toHaveBeenCalledTimes(1));
      expect(screen.queryByTestId("tags-outside-assignments")).toBeNull();
    });
  });

  describe("citations", () => {
    const cited = {
      documentId: 3,
      documentTitle: "Data Policy",
      documentSource: "policy.md",
      sectionHeading: "Scope",
      sectionPage: null,
      textSha256: "a",
      citedBy: null,
      citedAt: "2026-11-13T00:00:00",
      state: "drifted" as const,
      needsReview: true,
    };
    const edit = openEdit;

    beforeEach(() => {
      citeSpy.mockClear();
      unciteSpy.mockClear();
    });

    it("saves the Assignments require a citation switch", async () => {
      render(<TagsTab title="Tags" />);
      edit("finance");
      const toggle = screen.getByTestId("tags-requires-citation") as HTMLInputElement;
      expect(toggle.checked).toBe(false);
      fireEvent.click(toggle);
      fireEvent.click(screen.getByTestId("tags-save"));
      await waitFor(() => expect(updateSpy).toHaveBeenCalledTimes(1));
      expect(updateSpy.mock.calls[0][0].requiresCitation).toBe(true);
    });

    it("shows the saved switch of a tag that requires one", () => {
      mockTags = [{ ...USER_TAG, requiresCitation: true }];
      render(<TagsTab title="Tags" />);
      edit("finance");
      expect((screen.getByTestId("tags-requires-citation") as HTMLInputElement).checked).toBe(true);
    });

    const pick = async (testId: string, label: string) => {
      const input = screen.getByTestId(testId);
      fireEvent.click(input);
      await waitFor(() => {
        if (!input.getAttribute("aria-controls")) throw new Error("dropdown not open");
      });
      const box = document.getElementById(input.getAttribute("aria-controls") as string);
      fireEvent.click(
        within(box as HTMLElement).getByRole("option", { name: label, hidden: true }),
      );
    };
    const place = { documentId: 3, sectionHeading: "Scope", sectionPage: null };

    it("shows the why-it-exists field on a new tag and one Save sends it with the tag", async () => {
      render(<TagsTab title="Tags" />);
      fireEvent.click(screen.getByTestId("tags-create-button"));
      expect(screen.getByTestId("tags-defined-by")).toBeInTheDocument();
      fireEvent.change(screen.getByPlaceholderText(t("tagsTab.idPlaceholder")), {
        target: { value: "gdpr" },
      });
      await pick("tags-defined-by-picker-document", "Data Policy");
      await pick("tags-defined-by-picker-section", "Scope");
      fireEvent.click(screen.getByTestId("tags-defined-by-picker-add"));
      expect(await screen.findByTestId("tags-defined-by-row-3-h:Scope")).toHaveTextContent(
        "Data Policy · Scope",
      );
      // Picking cites nothing by itself: the list is the form's until Save.
      expect(citeSpy).not.toHaveBeenCalled();
      expect(upsertSpy).not.toHaveBeenCalled();
      fireEvent.click(screen.getByTestId("tags-save"));
      await waitFor(() => expect(upsertSpy).toHaveBeenCalledTimes(1));
      expect(upsertSpy.mock.calls[0][0].id).toBe("gdpr");
      expect(upsertSpy.mock.calls[0][0].citations).toEqual([place]);
      expect(updateSpy).not.toHaveBeenCalled();
      expect(citeSpy).not.toHaveBeenCalled();
    });

    it("fills the edit form with the tag's citations and sends a removal with Save", async () => {
      mockTags = [{ ...USER_TAG, citations: [cited], needsReview: true }];
      render(<TagsTab title="Tags" />);
      expect(screen.getByTestId("tags-needs-review-finance")).toBeInTheDocument();
      edit("finance");
      const list = screen.getByTestId("tags-defined-by");
      expect(within(list).getByTestId("tags-defined-by-row-3-h:Scope")).toHaveTextContent(
        "Data Policy · Scope",
      );
      fireEvent.click(within(list).getByTestId("tags-defined-by-remove-3-h:Scope"));
      expect(within(list).queryByTestId("tags-defined-by-row-3-h:Scope")).toBeNull();
      expect(unciteSpy).not.toHaveBeenCalled();
      fireEvent.click(screen.getByTestId("tags-save"));
      await waitFor(() => expect(updateSpy).toHaveBeenCalledTimes(1));
      expect(updateSpy.mock.calls[0][0].citations).toEqual([]);
      expect(unciteSpy).not.toHaveBeenCalled();
    });

    it("sends an edit's unchanged citations back as the whole set", async () => {
      mockTags = [{ ...USER_TAG, citations: [cited], needsReview: true }];
      render(<TagsTab title="Tags" />);
      edit("finance");
      fireEvent.click(screen.getByTestId("tags-save"));
      await waitFor(() => expect(updateSpy).toHaveBeenCalledTimes(1));
      expect(updateSpy.mock.calls[0][0].citations).toEqual([place]);
    });

    it("confirms a changed citation in the form and keeps it in the saved set", async () => {
      mockTags = [{ ...USER_TAG, citations: [cited], needsReview: true }];
      render(<TagsTab title="Tags" />);
      edit("finance");
      const list = screen.getByTestId("tags-defined-by");
      expect(within(list).getByTestId("citation-state-drifted")).toBeInTheDocument();
      fireEvent.click(within(list).getByTestId("tags-defined-by-confirm-3-h:Scope"));
      await waitFor(() => expect(citeSpy).toHaveBeenCalledWith("finance", cited));
      await waitFor(() => expect(within(list).queryByTestId("citation-state-drifted")).toBeNull());
      fireEvent.click(screen.getByTestId("tags-save"));
      await waitFor(() => expect(updateSpy).toHaveBeenCalledTimes(1));
      expect(updateSpy.mock.calls[0][0].citations).toEqual([place]);
    });
  });

  it("passes the selected reason and expiry policies to upsertTag", async () => {
    render(<TagsTab title="Tags" />);
    fireEvent.click(screen.getByTestId("tags-create-button"));
    fireEvent.change(idInput(), {
      target: { value: "gdpr" },
    });
    await pickPolicy("tags-reason-policy", t("tagsTab.policy_required"));
    await pickPolicy("tags-expires-policy", t("tagsTab.policy_hidden"));
    fireEvent.click(screen.getByTestId("tags-save"));
    await waitFor(() =>
      expect(upsertSpy).toHaveBeenCalledWith({
        id: "gdpr",
        description: "",
        appliesTo: ["source"],
        reasonPolicy: "required",
        expiresPolicy: "hidden",
        paramPolicy: "none",
        requiresCitation: false,
        required: false,
        citations: [],
        allowedDomains: [],
        copyToDerived: "never",
        sensitive: false,
      }),
    );
  });

  // REQ-2208 (amended 2026-11-26): the template's requirements are the panel's, not the row's.
  it("shows the reason and expiry policies in the panel's template section, not in the row", () => {
    render(<TagsTab title="Tags" />);
    // Default scope "source": finance is reason required, expiry hidden.
    const financeRow = screen.getByTestId("tags-row-finance");
    expect(within(financeRow).queryByText(/Reason:/)).toBeNull();
    expect(within(financeRow).queryByText(t("tagsTab.policy_required"))).toBeNull();
    fireEvent.click(financeRow);
    const template = screen.getByTestId("tags-template-read-finance");
    // Each label reads beside its value: reason required, expiry hidden.
    expect(template).toHaveTextContent(
      `${t("tagsTab.reasonPolicyLabel")}${t("tagsTab.policy_required")}`,
    );
    expect(template).toHaveTextContent(
      `${t("tagsTab.expiresPolicyLabel")}${t("tagsTab.policy_hidden")}`,
    );
    expect(screen.getByTestId("tags-template-finance-toggle")).toHaveTextContent(
      t("tagsTab.templateSection"),
    );
  });

  it("edit pre-fills the tag's policies", () => {
    render(<TagsTab title="Tags" />);
    openEdit("finance");
    expect(screen.getByTestId("tags-reason-policy")).toHaveValue(t("tagsTab.policy_required"));
    expect(screen.getByTestId("tags-expires-policy")).toHaveValue(t("tagsTab.policy_hidden"));
  });

  // REQ-1467: the value list is the closed set an assignment must name a member of.
  it("edits the value list of a system tag, whose own definition stays locked", async () => {
    render(<TagsTab title="Tags" />);
    fireEvent.click(screen.getByTestId("tags-scope-column"));
    fireEvent.click(screen.getByTestId("tags-row-entity"));
    expect(screen.queryByTestId("tags-edit-entity")).toBeNull();

    const editor = await screen.findByTestId("tags-values-entity");
    expect(within(editor).getByText("customer")).toBeTruthy();
    expect(within(editor).getByText("vendor")).toBeTruthy();

    // REQ-1968: Add is never disabled by an empty value; pressing it marks the value instead.
    const add = screen.getByTestId("tags-add-value-entity");
    expect(add).toBeEnabled();
    fireEvent.click(add);
    expect(upsertValueSpy).not.toHaveBeenCalled();
    expect(screen.getByTestId("tags-new-value-entity")).toHaveAttribute("aria-invalid", "true");

    fireEvent.change(screen.getByTestId("tags-new-value-entity"), {
      target: { value: "employee" },
    });
    fireEvent.change(screen.getByTestId("tags-new-value-desc-entity"), {
      target: { value: "A person on payroll" },
    });
    fireEvent.click(screen.getByTestId("tags-add-value-entity"));
    await waitFor(() =>
      expect(upsertValueSpy).toHaveBeenCalledWith("entity", "employee", "A person on payroll"),
    );

    fireEvent.click(screen.getByTestId("tags-value-delete-entity-vendor"));
    await waitFor(() => expect(deleteValueSpy).toHaveBeenCalledWith("entity", "vendor"));
  });

  it("offers no value editor for a tag that takes no parameter", () => {
    render(<TagsTab title="Tags" />);
    fireEvent.click(screen.getByTestId("tags-row-finance"));
    expect(screen.getByTestId("tags-detail-finance")).toBeInTheDocument();
    expect(screen.queryByTestId("tags-values-finance")).toBeNull();
  });

  it("counts assignments by base id, so parameterized uses are not reported as unused", () => {
    mockAssignments = [
      { tagId: "entity:customer", objectType: "column", tableId: 1, columnName: "name" },
      { tagId: "entity:vendor", objectType: "column", tableId: 2, columnName: "supplier" },
    ];
    render(<TagsTab title="Tags" />);
    fireEvent.click(screen.getByTestId("tags-scope-column"));
    expect(within(screen.getByTestId("tags-row-entity")).getByText("2")).toBeTruthy();
  });

  it("carries the chosen paramPolicy into upsertTag", async () => {
    render(<TagsTab title="Tags" />);
    fireEvent.click(screen.getByTestId("tags-create-button"));
    fireEvent.change(idInput(), {
      target: { value: "lifecycle" },
    });
    await pickPolicy("tags-param-policy", t("tagsTab.paramPolicy_required"));
    fireEvent.click(screen.getByTestId("tags-save"));
    await waitFor(() =>
      expect(upsertSpy).toHaveBeenCalledWith({
        id: "lifecycle",
        description: "",
        appliesTo: ["source"],
        reasonPolicy: "optional",
        expiresPolicy: "optional",
        paramPolicy: "required",
        requiresCitation: false,
        required: false,
        citations: [],
        allowedDomains: [],
        copyToDerived: "never",
        sensitive: false,
      }),
    );
  });

  it("sets whether a tag on columns is copied to derived ones, and offers it on no other", async () => {
    render(<TagsTab title="Tags" />);
    fireEvent.click(screen.getByTestId("tags-create-button"));
    fireEvent.change(idInput(), { target: { value: "confidential" } });
    expect(screen.queryByTestId("tags-copy-to-derived")).toBeNull();
    fireEvent.click(screen.getByRole("checkbox", { name: t("tagsTab.scope_column") }));
    await pickPolicy("tags-copy-to-derived", t("tagsTab.copyToDerived_any_use"));
    fireEvent.click(screen.getByTestId("tags-save"));
    await waitFor(() => expect(upsertSpy).toHaveBeenCalledTimes(1));
    expect(upsertSpy.mock.calls[0][0].copyToDerived).toBe("any_use");
  });

  it("shows a tag's Sensitive data option and saves it as it is, or as it is set", async () => {
    const held = mockTags;
    mockTags = held.map((tag) => (tag.id === "finance" ? { ...tag, sensitive: true } : tag));
    try {
      render(<TagsTab title="Tags" />);
      openEdit("finance");
      expect(screen.getByTestId("tags-sensitive")).toBeChecked();
      fireEvent.click(screen.getByTestId("tags-save"));
      await waitFor(() => expect(updateSpy).toHaveBeenCalledTimes(1));
      expect(updateSpy.mock.calls[0][0].sensitive).toBe(true);
    } finally {
      mockTags = held;
    }
  });

  it("duplicates a tag into the create form under a new id", async () => {
    render(<TagsTab title="Tags" />);
    fireEvent.click(screen.getByTestId("tags-row-finance"));
    fireEvent.click(screen.getByTestId("tags-duplicate-finance"));
    expect(idInput()).toHaveValue("finance-copy");
    expect(idInput()).not.toBeDisabled();
    fireEvent.click(screen.getByTestId("tags-save"));
    await waitFor(() => expect(upsertSpy).toHaveBeenCalledTimes(1));
    expect(upsertSpy.mock.calls[0][0].id).toBe("finance-copy");
    expect(upsertSpy.mock.calls[0][0].appliesTo).toEqual(["source", "table"]);
    expect(updateSpy).not.toHaveBeenCalled();
  });

  it("deletes a tag from its panel once the delete is confirmed", async () => {
    render(<TagsTab title="Tags" />);
    deleteFromPanel("finance");
    expect(deleteSpy).not.toHaveBeenCalled();
    await confirmDelete("finance");
    await waitFor(() => expect(deleteSpy).toHaveBeenCalledWith("finance"));
  });

  it("names the row filter that keeps a tag from being deleted", async () => {
    // REQ-1384: a tag that carries a row filter is refused deletion, and the refusal lists it.
    mockTags = [USER_TAG];
    deleteSpy.mockResolvedValueOnce({
      success: false,
      message: "Tag 'finance' is still referred to by: row_filter analyst on tag finance",
      code: "schema.tag_has_dependents",
      params: {
        tag: "finance",
        dependents: [
          {
            kind: "row_filter",
            id: 4,
            name: "analyst on tag finance",
            label: "analyst on tag finance",
            via: ["rls_rules.tag_id"],
          },
        ],
      },
    } as never);
    render(<TagsTab title="Tags" />);
    deleteFromPanel("finance");
    await confirmDelete("finance");
    const listed = await screen.findByTestId("dependents-row_filter");
    expect(listed).toHaveTextContent("analyst on tag finance");
  });

  it("does not delete when the confirm is dismissed", async () => {
    render(<TagsTab title="Tags" />);
    deleteFromPanel("finance");
    await screen.findByTestId("tags-delete-finance-confirm-dialog-confirm");
    fireEvent.click(screen.getByRole("button", { name: t("common.cancel"), hidden: true }));
    expect(deleteSpy).not.toHaveBeenCalled();
  });

  it("keeps the scope and the search it was left on, after a reload", () => {
    const first = render(<TagsTab title="Tags" />);
    fireEvent.click(screen.getByTestId("tags-scope-table"));
    fireEvent.change(screen.getByTestId("filter-input"), { target: { value: "pii" } });
    first.unmount();
    render(<TagsTab title="Tags" />);
    expect(screen.getByTestId("tags-scope-table")).toHaveAttribute("aria-selected", "true");
    expect(screen.getByTestId("filter-input")).toHaveValue("pii");
  });

  it("does not save a linked tag's scope over the reader's", () => {
    const first = render(<TagsTab title="Tags" />);
    fireEvent.click(screen.getByTestId("tags-scope-column"));
    first.unmount();
    const linked = render(<TagsTab title="Tags" />, {
      initialEntries: ["/admin/tags?tag=finance"],
    });
    expect(screen.getByTestId("tags-row-finance")).toBeInTheDocument();
    // Closing the panel forgets the tag (REQ-2260), so the next visit opens on no tag.
    fireEvent.click(screen.getByRole("button", { name: t("tablesPage.closeDetail") }));
    linked.unmount();
    render(<TagsTab title="Tags" />);
    expect(screen.getByTestId("tags-scope-column")).toHaveAttribute("aria-selected", "true");
  });
});
