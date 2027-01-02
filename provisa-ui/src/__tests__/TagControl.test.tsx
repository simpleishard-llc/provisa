// Copyright (c) 2026 Kenneth Stott
// Canary: d4b7f0e2-8a15-4c39-b6d1-5f9e2a7c8310
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

import { describe, it, expect, vi, beforeEach, afterEach } from "vitest";
import { render, screen, fireEvent, waitFor } from "../test-utils/render";
import { offeredTagsFor } from "../test-utils/offeredTags";
import type { Tag, TagAssignment, TagTarget } from "../types/admin";
import { TagControl } from "../components/TagControl";

const assignSpy = vi.fn(async () => ({ success: true, message: "ok" }));
const unassignSpy = vi.fn(async () => ({ success: true, message: "ok" }));

let mockTags: Tag[] = [];
// The tags the server places outside the object's domains (offeredTags), per test.
let notOffered: ReadonlySet<string> = new Set();
let mockAssignments: TagAssignment[] = [];

// Spread the real module: vmThreads + fileParallelism:false share one module registry, so a
// replace-everything factory here leaks into other files (see ScheduledTasks.test.tsx).
vi.mock("../hooks/useTagQueries", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../hooks/useAdminQueries")>()),
  useTags: () => ({ tags: mockTags, loading: false }),
  useTagAssignments: () => ({ tagAssignments: mockAssignments, refetch: vi.fn() }),
  useAssignTag: () => ({ assignTag: assignSpy }),
  useUnassignTag: () => ({ unassignTag: unassignSpy }),
  useOfferedTags: (target: TagTarget) => offeredTagsFor(mockTags, target, notOffered),
}));

// A column's term, as the pii flow reads it: none unless a test names one.
const termByRef = vi.hoisted(() => ({ term: null as unknown }));
vi.mock("../api/glossary", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../api/glossary")>()),
  fetchGlossaryTermByRef: vi.fn(async () => termByRef.term),
}));
const navigateTo = vi.hoisted(() => vi.fn());
vi.mock("react-router-dom", async (importOriginal) => ({
  ...(await importOriginal<typeof import("react-router-dom")>()),
  useNavigate: () => navigateTo,
}));

describe("TagControl", () => {
  beforeEach(() => {
    notOffered = new Set();
    termByRef.term = null;
    navigateTo.mockClear();
    assignSpy.mockClear();
    unassignSpy.mockClear();
    mockTags = [
      {
        id: "deprecated",
        description: "Marked for removal",
        appliesTo: ["source", "table", "column", "relationship"],
        isSystem: true,
        derived: false,
        reasonPolicy: "required",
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
      },
      {
        id: "pii",
        description: "Personally identifiable",
        appliesTo: ["column"],
        isSystem: true,
        derived: false,
        reasonPolicy: "optional",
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
      },
      {
        id: "finance",
        description: "Finance domain",
        appliesTo: ["table"],
        isSystem: false,
        derived: false,
        reasonPolicy: "hidden",
        expiresPolicy: "required",
        paramPolicy: "none",
        copyToDerived: "never",
        sensitive: false,
        requiresCitation: false,
        required: false,
        allowedDomains: [],
        citations: [],
        needsReview: false,
        paramValues: [],
      },
      {
        id: "beta",
        description: "Beta command",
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
      },
      {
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
      },
      {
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
      },
    ];
    mockAssignments = [
      {
        tagId: "deprecated",
        objectType: "table",
        tableId: 7,
        reason: "Replaced by orders_v2",
        expiresOn: "2020-01-01",
      },
      { tagId: "finance", objectType: "table", tableId: 8 },
      { tagId: "pii", objectType: "column", tableId: 7, columnName: "email" },
      { tagId: "deprecated", objectType: "source", sourceId: "pg", reason: "Legacy source" },
      { tagId: "beta", objectType: "command", commandName: "send_email" },
      { tagId: "entity:customer", objectType: "column", tableId: 7, columnName: "cust_name" },
    ];
  });

  it("renders pills only for this object's assignments", () => {
    render(<TagControl objectType="table" tableId={7} />);
    expect(screen.getByTestId("tag-pill-deprecated")).toBeInTheDocument();
    expect(screen.queryByTestId("tag-pill-finance")).toBeNull();
    expect(screen.queryByTestId("tag-pill-pii")).toBeNull();
  });

  it("picker lists only tags whose appliesTo includes the objectType", async () => {
    render(<TagControl objectType="table" tableId={7} />);
    fireEvent.click(screen.getByTestId("tag-picker-toggle"));
    await screen.findByTestId("tag-option-deprecated");
    expect(screen.getByTestId("tag-option-finance")).toBeInTheDocument();
    expect(screen.queryByTestId("tag-option-pii")).toBeNull();
  });

  it("picker offers only the tags the server offers on the object, by its domains", async () => {
    // REQ-2208: finance applies to tables, but the server places table 7 outside its domains.
    notOffered = new Set(["finance"]);
    render(<TagControl objectType="table" tableId={7} />);
    fireEvent.click(screen.getByTestId("tag-picker-toggle"));
    await screen.findByTestId("tag-option-deprecated");
    expect(screen.queryByTestId("tag-option-finance")).toBeNull();
  });

  it("picker keeps a tag already on the object outside its domains, so it can be taken off", async () => {
    // Narrowing a tag's domains removes no assignment: table 8 keeps finance, unchecked here.
    notOffered = new Set(["finance"]);
    render(<TagControl objectType="table" tableId={8} />);
    fireEvent.click(screen.getByTestId("tag-picker-toggle"));
    fireEvent.click(await screen.findByTestId("tag-option-finance"));
    await waitFor(() =>
      expect(unassignSpy).toHaveBeenCalledWith(expect.objectContaining({ tagId: "finance" })),
    );
  });

  it("picker never offers a derived tag, which the server refuses to assign", async () => {
    // REQ-1443: the tag reports what the table's own registration already says. A checkbox for it
    // would be a control whose only outcome is an error.
    render(<TagControl objectType="table" tableId={7} />);
    fireEvent.click(screen.getByTestId("tag-picker-toggle"));
    await screen.findByTestId("tag-option-deprecated");
    expect(screen.queryByTestId("tag-option-data_quality")).toBeNull();
  });

  it("checking opens the inline form; Apply calls assignTag with identifiers and reason", async () => {
    render(<TagControl objectType="column" tableId={7} columnName="name" />);
    fireEvent.click(screen.getByTestId("tag-picker-toggle"));
    const option = await screen.findByTestId("tag-option-pii");
    fireEvent.click(option);
    // Checking no longer assigns immediately; it opens the inline form.
    expect(assignSpy).not.toHaveBeenCalled();
    // A column's pii first reads its term; with none, the tag's own form.
    fireEvent.click(await screen.findByTestId("tag-apply-pii"));
    expect(assignSpy).toHaveBeenCalledWith(
      {
        tagId: "pii",
        objectType: "column",
        sourceId: undefined,
        tableId: 7,
        columnName: "name",
        relationshipId: undefined,
        reason: null,
        expiresOn: null,
      },
      [],
    );
    expect(unassignSpy).not.toHaveBeenCalled();
  });

  it("cancel collapses the form without assigning", async () => {
    render(<TagControl objectType="table" tableId={8} />);
    fireEvent.click(screen.getByTestId("tag-picker-toggle"));
    fireEvent.click(await screen.findByTestId("tag-option-deprecated"));
    fireEvent.click(screen.getByTestId("tag-cancel-deprecated"));
    expect(screen.queryByTestId("tag-apply-deprecated")).toBeNull();
    expect(screen.getByTestId("tag-option-deprecated")).not.toBeChecked();
    expect(assignSpy).not.toHaveBeenCalled();
  });

  it("hidden reasonPolicy hides the reason input; required expiresPolicy gates Apply", async () => {
    render(<TagControl objectType="table" tableId={9} />);
    fireEvent.click(screen.getByTestId("tag-picker-toggle"));
    fireEvent.click(await screen.findByTestId("tag-option-finance"));
    expect(screen.queryByTestId("tag-reason-finance")).toBeNull();
    const apply = screen.getByTestId("tag-apply-finance");
    expect(apply).toBeDisabled();
    fireEvent.change(screen.getByTestId("tag-expires-finance"), {
      target: { value: "2027-06-30" },
    });
    expect(apply).not.toBeDisabled();
    fireEvent.click(apply);
    expect(assignSpy).toHaveBeenCalledWith(
      {
        tagId: "finance",
        objectType: "table",
        sourceId: undefined,
        tableId: 9,
        columnName: undefined,
        relationshipId: undefined,
        reason: null,
        expiresOn: "2027-06-30",
      },
      [],
    );
  });

  it("hidden expiresPolicy hides the expiry input", async () => {
    render(<TagControl objectType="column" tableId={7} columnName="name" />);
    fireEvent.click(screen.getByTestId("tag-picker-toggle"));
    fireEvent.click(await screen.findByTestId("tag-option-pii"));
    expect(await screen.findByTestId("tag-reason-pii")).toBeInTheDocument();
    expect(screen.queryByTestId("tag-expires-pii")).toBeNull();
    expect(screen.getByTestId("tag-apply-pii")).not.toBeDisabled();
  });

  it("required reasonPolicy disables Apply until a reason is entered; Apply passes reason and expiresOn", async () => {
    render(<TagControl objectType="table" tableId={8} />);
    fireEvent.click(screen.getByTestId("tag-picker-toggle"));
    fireEvent.click(await screen.findByTestId("tag-option-deprecated"));
    const apply = screen.getByTestId("tag-apply-deprecated");
    expect(apply).toBeDisabled();
    fireEvent.change(screen.getByTestId("tag-reason-deprecated"), {
      target: { value: "Superseded" },
    });
    fireEvent.change(screen.getByTestId("tag-expires-deprecated"), {
      target: { value: "2027-01-31" },
    });
    expect(apply).not.toBeDisabled();
    fireEvent.click(apply);
    expect(assignSpy).toHaveBeenCalledWith(
      {
        tagId: "deprecated",
        objectType: "table",
        sourceId: undefined,
        tableId: 8,
        columnName: undefined,
        relationshipId: undefined,
        reason: "Superseded",
        expiresOn: "2027-01-31",
      },
      [],
    );
  });

  it("unchecking an assigned tag calls unassignTag immediately", async () => {
    render(<TagControl objectType="source" sourceId="pg" />);
    fireEvent.click(screen.getByTestId("tag-picker-toggle"));
    const option = await screen.findByTestId("tag-option-deprecated");
    expect(option).toBeChecked();
    fireEvent.click(option);
    expect(unassignSpy).toHaveBeenCalledWith({
      tagId: "deprecated",
      objectType: "source",
      sourceId: "pg",
      tableId: undefined,
      columnName: undefined,
      relationshipId: undefined,
    });
    expect(assignSpy).not.toHaveBeenCalled();
  });

  it("pill tooltip shows the registry description, reason, and planned removal", async () => {
    render(<TagControl objectType="table" tableId={7} />);
    fireEvent.mouseEnter(screen.getByTestId("tag-pill-deprecated"));
    expect(await screen.findByText("Marked for removal")).toBeInTheDocument();
    expect(screen.getByText("Replaced by orders_v2")).toBeInTheDocument();
    expect(screen.getByText("Planned removal: 2020-01-01")).toBeInTheDocument();
  });

  it("deprecated pill switches to filled variant when expiresOn is past", () => {
    render(<TagControl objectType="table" tableId={7} />);
    expect(screen.getByTestId("tag-pill-deprecated")).toHaveAttribute("data-variant", "filled");
  });

  it("edit affordance pre-fills the form and Apply re-assigns with the new reason", async () => {
    render(<TagControl objectType="source" sourceId="pg" />);
    fireEvent.click(screen.getByTestId("tag-picker-toggle"));
    fireEvent.click(await screen.findByTestId("tag-edit-deprecated"));
    const reasonInput = screen.getByTestId("tag-reason-deprecated");
    expect(reasonInput).toHaveValue("Legacy source");
    fireEvent.change(reasonInput, { target: { value: "Retiring Q3" } });
    fireEvent.click(screen.getByTestId("tag-apply-deprecated"));
    expect(assignSpy).toHaveBeenCalledWith(
      {
        tagId: "deprecated",
        objectType: "source",
        sourceId: "pg",
        tableId: undefined,
        columnName: undefined,
        relationshipId: undefined,
        reason: "Retiring Q3",
        expiresOn: null,
      },
      [],
    );
  });

  it("command objectType: pills match by commandName, picker filters to command-scoped tags, assign carries commandName", async () => {
    render(<TagControl objectType="command" commandName="refund_order" />);
    // "send_email" holds the beta assignment; this command has none.
    expect(screen.queryByTestId("tag-pill-beta")).toBeNull();
    fireEvent.click(screen.getByTestId("tag-picker-toggle"));
    const option = await screen.findByTestId("tag-option-beta");
    expect(screen.queryByTestId("tag-option-deprecated")).toBeNull();
    expect(screen.queryByTestId("tag-option-finance")).toBeNull();
    expect(screen.queryByTestId("tag-option-pii")).toBeNull();
    expect(option).not.toBeChecked();
    fireEvent.click(option);
    fireEvent.click(screen.getByTestId("tag-apply-beta"));
    expect(assignSpy).toHaveBeenCalledWith(
      {
        tagId: "beta",
        objectType: "command",
        sourceId: undefined,
        tableId: undefined,
        columnName: undefined,
        relationshipId: undefined,
        commandName: "refund_order",
        reason: null,
        expiresOn: null,
      },
      [],
    );
  });

  it("command objectType: renders the pill for its own assignment", () => {
    render(<TagControl objectType="command" commandName="send_email" />);
    expect(screen.getByTestId("tag-pill-beta")).toBeInTheDocument();
  });

  // REQ-1467: a parameterized tag is assigned as "entity:customer" — the parameter is part of the
  // assignment, and the registry row it belongs to is the base id.
  it("pill shows the assignment's parameter, not the bare registry id", () => {
    render(<TagControl objectType="column" tableId={7} columnName="cust_name" />);
    expect(screen.getByTestId("tag-pill-entity")).toHaveTextContent("entity:customer");
  });

  it("required paramPolicy gates Apply until a value is picked, then sends the parameterized id", async () => {
    render(<TagControl objectType="column" tableId={7} columnName="supplier" />);
    fireEvent.click(screen.getByTestId("tag-picker-toggle"));
    fireEvent.click(await screen.findByTestId("tag-option-entity"));
    const apply = screen.getByTestId("tag-apply-entity");
    expect(apply).toBeDisabled();
    fireEvent.click(screen.getByTestId("tag-param-entity"));
    // The list opens in place inside the popover, which scrolls (overflow auto). jsdom has no layout,
    // so floating-ui's hide middleware sees a zero-size reference inside that clipping box and the
    // list carries display: none; its options are queried with hidden, as TagCitations' picks are.
    fireEvent.click(await screen.findByRole("option", { name: "vendor", hidden: true }));
    expect(apply).not.toBeDisabled();
    fireEvent.click(apply);
    expect(assignSpy).toHaveBeenCalledWith(
      {
        tagId: "entity:vendor",
        objectType: "column",
        sourceId: undefined,
        tableId: 7,
        columnName: "supplier",
        relationshipId: undefined,
        commandName: undefined,
        reason: null,
        expiresOn: null,
      },
      [],
    );
  });

  it("editing an existing parameterized assignment seeds the picked value", async () => {
    render(<TagControl objectType="column" tableId={7} columnName="cust_name" />);
    fireEvent.click(screen.getByTestId("tag-picker-toggle"));
    fireEvent.click(await screen.findByTestId("tag-edit-entity"));
    expect(screen.getByTestId("tag-param-entity")).toHaveValue("customer — A buying party");
  });

  it("unassigning a parameterized tag sends the base id, which the server matches on", async () => {
    render(<TagControl objectType="column" tableId={7} columnName="cust_name" />);
    fireEvent.click(screen.getByTestId("tag-picker-toggle"));
    const option = await screen.findByTestId("tag-option-entity");
    expect(option).toBeChecked();
    fireEvent.click(option);
    expect(unassignSpy).toHaveBeenCalledWith({
      tagId: "entity",
      objectType: "column",
      sourceId: undefined,
      tableId: 7,
      columnName: "cust_name",
      relationshipId: undefined,
      commandName: undefined,
    });
  });

  it("readOnly renders pills without a picker icon", () => {
    render(<TagControl objectType="table" tableId={7} readOnly />);
    expect(screen.getByTestId("tag-pill-deprecated")).toBeInTheDocument();
    expect(screen.queryByTestId("tag-picker-toggle")).toBeNull();
  });
});

// REQ-2145: pii on a column whose term is a Property goes on the term -- every column with the
// same meaning -- or on the column alone with a reason; a column pii through its term says so, and
// is unmarked on the term.
describe("TagControl: pii on a column", () => {
  const EMAIL = {
    id: 7,
    name: "Email",
    definition: "An address mail reaches.",
    ref_count: 3,
    table_count: 0,
    tags: [],
  };
  beforeEach(() => {
    assignSpy.mockClear();
    unassignSpy.mockClear();
    navigateTo.mockClear();
    mockAssignments = [];
    termByRef.term = EMAIL;
  });

  const openPii = async (piiTerm?: string) => {
    render(<TagControl objectType="column" tableId={1} columnName="email" piiTerm={piiTerm} />);
    fireEvent.click(screen.getByTestId("tag-picker-toggle"));
    fireEvent.click(await screen.findByTestId("tag-option-pii"));
  };

  it("asks whether to mark the other columns that mean the term, and marks the term on Yes", async () => {
    await openPii();
    expect(await screen.findByTestId("pii-also-term")).toHaveTextContent(
      "Also mark the 2 other columns that mean 'Email'?",
    );
    fireEvent.click(screen.getByTestId("pii-yes"));
    await waitFor(() =>
      expect(assignSpy).toHaveBeenCalledWith({
        tagId: "pii",
        objectType: "column",
        tableId: 1,
        columnName: "email",
        alsoTerm: true,
      }),
    );
  });

  it("marks this column alone, with the reason it needs", async () => {
    await openPii();
    fireEvent.click(await screen.findByTestId("pii-just-this"));
    // REQ-1968: Apply is never disabled by the empty reason; pressing it marks the reason.
    const apply = screen.getByTestId("pii-apply");
    expect(apply).toBeEnabled();
    fireEvent.click(apply);
    expect(assignSpy).not.toHaveBeenCalled();
    expect(screen.getByTestId("pii-reason")).toHaveAttribute("aria-invalid", "true");
    fireEvent.change(screen.getByTestId("pii-reason"), { target: { value: "holds a phone too" } });
    fireEvent.click(apply);
    await waitFor(() =>
      expect(assignSpy).toHaveBeenCalledWith({
        tagId: "pii",
        objectType: "column",
        tableId: 1,
        columnName: "email",
        reason: "holds a phone too",
      }),
    );
  });

  it("says a draft term must be defined to be marked, and opens it", async () => {
    assignSpy.mockResolvedValueOnce({
      success: false,
      message: "define it",
      code: "tag.term_not_live",
      params: { term: "Email" },
    } as never);
    await openPii();
    fireEvent.click(await screen.findByTestId("pii-yes"));
    expect(await screen.findByTestId("pii-refusal")).toHaveTextContent(
      "Define 'Email' to mark it.",
    );
    fireEvent.click(screen.getByTestId("pii-define-term"));
    expect(navigateTo).toHaveBeenCalledWith("/context/ontology?term=7");
  });

  it("shows a column pii through its term, and unmarks it on the term", async () => {
    await openPii("Email");
    expect(screen.getByTestId("tag-pill-pii")).toBeInTheDocument();
    // Its box is checked by the term's mark; unchecking it asks how.
    fireEvent.click(screen.getByTestId("tag-option-pii"));
    expect(await screen.findByTestId("pii-inherited")).toHaveTextContent(
      "This column is PII because it means Email.",
    );
    fireEvent.click(screen.getByTestId("pii-unmark-term"));
    await waitFor(() =>
      expect(unassignSpy).toHaveBeenCalledWith({ tagId: "pii", objectType: "term", termId: 7 }),
    );
  });

  it("marks a column with no term as any other tag", async () => {
    termByRef.term = null;
    await openPii();
    expect(await screen.findByTestId("tag-apply-pii")).toBeInTheDocument();
    expect(screen.queryByTestId("pii-also-term")).toBeNull();
  });
});

// REQ-2208: a row rule, a role and a metric carry tags as the model's objects do -- each chip shows
// its own object's tags, offers the tags that apply to its kind, and names its object to the server.
describe("TagControl: row rules, roles and metrics", () => {
  const cases = [
    {
      objectType: "rls_rule" as const,
      props: { rlsRuleId: 4 },
      other: { rlsRuleId: 5 },
      target: { rlsRuleId: 4 },
      testId: "tag-control-rls_rule-4",
    },
    {
      objectType: "role" as const,
      props: { roleId: "analyst" },
      other: { roleId: "steward" },
      target: { roleId: "analyst" },
      testId: "tag-control-role-analyst",
    },
    {
      objectType: "metric" as const,
      props: { metricName: "revenue" },
      other: { metricName: "margin" },
      target: { metricName: "revenue" },
      testId: "tag-control-metric-revenue",
    },
  ];

  beforeEach(() => {
    assignSpy.mockClear();
    unassignSpy.mockClear();
    mockTags = [
      {
        id: "reviewed",
        description: "Reviewed against the access policy",
        appliesTo: ["rls_rule", "role", "metric"],
        isSystem: false,
        derived: false,
        reasonPolicy: "optional",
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
      },
      {
        id: "audited",
        description: "Audited this quarter",
        appliesTo: ["rls_rule", "role", "metric"],
        isSystem: false,
        derived: false,
        reasonPolicy: "optional",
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
      },
      {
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
        requiresCitation: false,
        required: false,
        allowedDomains: [],
        citations: [],
        needsReview: false,
        paramValues: [],
      },
    ];
    mockAssignments = cases.flatMap((c) => [
      { tagId: "reviewed", objectType: c.objectType, ...c.target },
      { tagId: "audited", objectType: c.objectType, ...c.other },
    ]);
  });

  it.each(cases)("$objectType: shows its own tags only", ({ objectType, props, testId }) => {
    render(<TagControl objectType={objectType} {...props} />);
    expect(screen.getByTestId(testId)).toBeInTheDocument();
    expect(screen.getByTestId("tag-pill-reviewed")).toBeInTheDocument();
    expect(screen.queryByTestId("tag-pill-audited")).toBeNull();
  });

  it.each(cases)(
    "$objectType: offers the tags that apply to it and assigns one on its object",
    async ({ objectType, props, target }) => {
      render(<TagControl objectType={objectType} {...props} />);
      fireEvent.click(screen.getByTestId("tag-picker-toggle"));
      const option = await screen.findByTestId("tag-option-audited");
      expect(screen.queryByTestId("tag-option-finance")).toBeNull();
      fireEvent.click(option);
      fireEvent.click(screen.getByTestId("tag-apply-audited"));
      await waitFor(() => expect(assignSpy).toHaveBeenCalledTimes(1));
      expect(assignSpy).toHaveBeenCalledWith(
        expect.objectContaining({
          tagId: "audited",
          objectType,
          tableId: undefined,
          commandName: undefined,
          ...target,
        }),
        [],
      );
    },
  );

  it.each(cases)(
    "$objectType: unchecking its tag unassigns it from its object",
    async ({ objectType, props, target }) => {
      render(<TagControl objectType={objectType} {...props} />);
      fireEvent.click(screen.getByTestId("tag-picker-toggle"));
      const option = await screen.findByTestId("tag-option-reviewed");
      expect(option).toBeChecked();
      fireEvent.click(option);
      await waitFor(() => expect(unassignSpy).toHaveBeenCalledTimes(1));
      expect(unassignSpy).toHaveBeenCalledWith(
        expect.objectContaining({ tagId: "reviewed", objectType, ...target }),
      );
    },
  );
});

// REQ-2277: a dropdown stays on screen. The picker lists every tag with its description, so on a
// column near the bottom of the page it flipped above and ran off the top of the window. Each
// dropdown is bounded to the space beside its target and scrolls inside.
describe("TagControl: dropdowns fit the window", () => {
  // jsdom lays nothing out and reports a 0x0 window; give it one, so the space left is measurable.
  const VIEWPORT_HEIGHT = 600;
  beforeEach(() => {
    Object.defineProperty(document.documentElement, "clientHeight", {
      configurable: true,
      value: VIEWPORT_HEIGHT,
    });
    Object.defineProperty(document.documentElement, "clientWidth", {
      configurable: true,
      value: 1280,
    });
    mockTags = [
      {
        id: "deprecated",
        description: "Marked for removal",
        appliesTo: ["table"],
        isSystem: true,
        derived: false,
        reasonPolicy: "required",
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
      },
    ];
    mockAssignments = [
      { tagId: "deprecated", objectType: "table", tableId: 7, reason: "Replaced by orders_v2" },
    ];
  });
  afterEach(() => {
    delete (document.documentElement as unknown as Record<string, unknown>).clientHeight;
    delete (document.documentElement as unknown as Record<string, unknown>).clientWidth;
  });

  async function expectBounded(inside: HTMLElement) {
    const dropdown = inside.closest<HTMLElement>(".mantine-Popover-dropdown");
    expect(dropdown).not.toBeNull();
    await waitFor(() => expect(dropdown!.style.maxHeight).toMatch(/^\d+(\.\d+)?px$/));
    const maxHeight = parseFloat(dropdown!.style.maxHeight);
    expect(maxHeight).toBeGreaterThan(0);
    expect(maxHeight).toBeLessThanOrEqual(VIEWPORT_HEIGHT);
    expect(dropdown!.style.overflowY).toBe("auto");
  }

  it("the picker's dropdown is bounded to the window and scrolls inside", async () => {
    render(<TagControl objectType="table" tableId={7} />);
    fireEvent.click(screen.getByTestId("tag-picker-toggle"));
    await expectBounded(await screen.findByTestId("tag-option-deprecated"));
  });

  it("a pill's dropdown is bounded to the window and scrolls inside", async () => {
    render(<TagControl objectType="table" tableId={7} />);
    fireEvent.click(screen.getByTestId("tag-pill-deprecated"));
    await expectBounded(await screen.findByTestId("tag-detail-deprecated"));
  });
});
