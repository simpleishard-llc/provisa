// Copyright (c) 2026 SimpleIsHard LLC
// Canary: 6d06e231-65d5-4bb2-b5bb-3c864657176e
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2141 (amended 2026-12-05, "a term with row-reference columns can be grounded in a table"):
// the term editor offers Grounded in tables on the server's rule -- a table is offered as the
// term's Class when it is keyed and every column the term holds is its key or a reference to it --
// and says, for each table it does not offer, which columns block it.

import { beforeEach, describe, expect, it, vi } from "vitest";
import { fireEvent, render, screen, waitFor, within } from "../test-utils/render";
import i18n from "../i18n";
import type { ClassTable, GlossaryTermDetail } from "../api/glossary";

const t = i18n.getFixedT("en");

const api = vi.hoisted(() => ({ classTables: [] as unknown[] }));
vi.mock("../api/glossary", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../api/glossary")>()),
  listTermTables: vi.fn(async () => []),
  listClassTables: vi.fn(async () => api.classTables),
}));
vi.mock("../api/actions", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../api/actions")>()),
  fetchActions: vi.fn(async () => ({ functions: [] })),
}));
vi.mock("../components/admin/claimColumns", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../components/admin/claimColumns")>()),
  columnTerms: vi.fn(async () => new Map()),
}));
vi.mock("../context/AuthContext", () => ({
  useAuth: () => ({ capabilities: ["glossary_read", "glossary_rw"], actingRoles: "analyst" }),
}));
// events (11) is keyed by event_id; alerts.event_ref (12) is declared many-to-one into it.
vi.mock("../hooks/useAdminQueries", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../hooks/useAdminQueries")>()),
  useTables: () => ({
    tables: [
      {
        id: 11,
        domainId: "sales",
        tableName: "events",
        draft: false,
        columns: [{ columnName: "event_id", isPrimaryKey: true }, { columnName: "churn_flag" }],
      },
      {
        id: 12,
        domainId: "sales",
        tableName: "alerts",
        draft: false,
        columns: [{ columnName: "event_ref" }, { columnName: "note" }],
      },
    ],
    loading: false,
  }),
  useRelationships: () => ({
    relationships: [
      {
        sourceTableId: 12,
        sourceColumn: "event_ref",
        targetTableId: 11,
        cardinality: "many-to-one",
        viaTableId: null,
      },
    ],
    loading: false,
  }),
}));

import { TermEditForm } from "../components/admin/TermEditForm";

const ref = (table_id: number, table_name: string, column_name: string) => ({
  table_id,
  column_name,
  source_id: "erp",
  schema_name: "public",
  table_name,
  alias: null,
  domain_id: "sales",
});

const term = (refs: GlossaryTermDetail["refs"]): GlossaryTermDetail => ({
  id: 1,
  name: "Event",
  definition: "Something that happened.",
  calculation_method: null,
  is_abstract: refs.length === 0,
  deprecated: false,
  ref_count: refs.length,
  table_count: 0,
  identity_gap: false,
  related_to: 0,
  findings: 0,
  status: "approved",
  status_reason: null,
  status_by: null,
  retire_on: null,
  export_excluded: false,
  retired: false,
  grounding: "grounded",
  agent_visible: true,
  domains: [],
  refs,
  command_refs: [],
  uncovered: [],
  tags: [],
  pending_on: [],
  curatable: true,
  iri: null,
  entity: null,
  can_make_entity: false,
  edges_rejected: [],
  edges_out: [],
  edges_in: [],
  experts: [],
});

const renderForm = (detail: GlossaryTermDetail) =>
  render(
    <TermEditForm
      term={detail}
      otherTermOptions={[]}
      relTypeOptions={[]}
      kindOptions={[]}
      memberOptions={[]}
      domainOptions={[]}
      domainsEnabled={false}
      relLabel={() => ""}
      navigateToTerm={() => undefined}
      onSaved={async () => undefined}
      onCancel={() => undefined}
      onTermCreated={() => undefined}
    />,
  );

const SELECT = "glossary-grounded-tables-select";
/** The help text under a field: its input's description. */
const hintOf = (testid: string) =>
  document.getElementById(
    screen.getByTestId(testid).getAttribute("aria-describedby") as string,
  ) as HTMLElement;

async function openSelect(testid: string): Promise<HTMLElement> {
  const input = screen.getByTestId(testid);
  fireEvent.click(input);
  await waitFor(() => {
    if (!input.getAttribute("aria-controls")) throw new Error("dropdown not open");
  });
  return document.getElementById(input.getAttribute("aria-controls") as string) as HTMLElement;
}

const keyed = (table_id: number, blocking: ClassTable["blocking"] = []): ClassTable => ({
  table_id,
  keyed: true,
  groundable: blocking.length === 0,
  blocking,
  unread: 0,
});

describe("Grounded in tables (REQ-2141)", () => {
  beforeEach(() => {
    api.classTables = [];
  });

  it("offers a table as the Class of a term whose columns all refer to its rows", async () => {
    // events.event_id is events' key and alerts.event_ref references it: both refer to an event's
    // row, so events is offered; neither refers to an alert's row.
    api.classTables = [
      keyed(11),
      keyed(12, [
        { table_id: 11, column_name: "event_id" },
        { table_id: 12, column_name: "event_ref" },
      ]),
    ];
    renderForm(term([ref(11, "events", "event_id"), ref(12, "alerts", "event_ref")]));
    await waitFor(() => expect(screen.getByTestId(SELECT)).toBeEnabled());
    const listbox = await openSelect(SELECT);
    const option = (label: string) =>
      within(listbox).getByText(label).closest('[role="option"]') as HTMLElement;
    expect(option("sales.events")).not.toHaveAttribute("data-combobox-disabled");
    expect(option("sales.alerts")).toHaveAttribute("data-combobox-disabled");
    expect(
      within(listbox).getByText(
        t("glossaryTab.groundBlocked", {
          columns: "sales.events.event_id, sales.alerts.event_ref",
        }),
      ),
    ).toBeInTheDocument();
  });

  it("offers a table the server says a term's refs allow, though no loaded column marks them keys (#383)", async () => {
    // alerts.note is no declared key or many-to-one column of the loaded tables; the server's rule
    // (an inferred key, a name column) still lets alerts' Class hold it, so alerts is offered.
    api.classTables = [keyed(11, [{ table_id: 12, column_name: "note" }]), keyed(12)];
    renderForm(term([ref(12, "alerts", "note")]));
    await waitFor(() => expect(screen.getByTestId(SELECT)).toBeEnabled());
    const listbox = await openSelect(SELECT);
    const option = (label: string) =>
      within(listbox).getByText(label).closest('[role="option"]') as HTMLElement;
    expect(option("sales.alerts")).not.toHaveAttribute("data-combobox-disabled");
    expect(option("sales.events")).toHaveAttribute("data-combobox-disabled");
  });

  it("is disabled for a term holding a value column, naming it", async () => {
    api.classTables = [
      keyed(11, [{ table_id: 12, column_name: "note" }]),
      keyed(12, [{ table_id: 12, column_name: "note" }]),
    ];
    renderForm(term([ref(12, "alerts", "note")]));
    await waitFor(() =>
      expect(hintOf(SELECT)).toHaveTextContent(
        t("glossaryTab.groundBlocked", { columns: "sales.alerts.note" }),
      ),
    );
    expect(screen.getByTestId(SELECT)).toBeDisabled();
  });

  it("names a claimed column as what stops a concept being a table's Class", async () => {
    api.classTables = [keyed(11), keyed(12)];
    renderForm(term([]));
    await waitFor(() => expect(screen.getByTestId(SELECT)).toBeEnabled());
    const listbox = await openSelect("glossary-claim-columns");
    fireEvent.click(within(listbox).getByText("sales.events.churn_flag"));
    await waitFor(() =>
      expect(hintOf(SELECT)).toHaveTextContent(
        t("glossaryTab.groundBlocked", { columns: "sales.events.churn_flag" }),
      ),
    );
    expect(screen.getByTestId(SELECT)).toBeDisabled();
  });

  it("says columns outside the caller's grants block it, naming none", async () => {
    api.classTables = [{ table_id: 11, keyed: true, groundable: false, blocking: [], unread: 2 }];
    renderForm(term([]));
    await waitFor(() =>
      expect(hintOf(SELECT)).toHaveTextContent(t("glossaryTab.groundBlockedUnread")),
    );
    expect(screen.getByTestId(SELECT)).toBeDisabled();
  });

  it("says no table can be the Class when none has a key", async () => {
    api.classTables = [
      { table_id: 11, keyed: false, groundable: false, blocking: [], unread: 0 },
      { table_id: 12, keyed: false, groundable: false, blocking: [], unread: 0 },
    ];
    renderForm(term([]));
    await waitFor(() =>
      expect(hintOf(SELECT)).toHaveTextContent(t("glossaryTab.groundNoKeyedTable")),
    );
    expect(screen.getByTestId(SELECT)).toBeDisabled();
  });
});
