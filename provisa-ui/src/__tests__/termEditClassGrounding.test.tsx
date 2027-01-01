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
// and says, for each table it does not offer, which columns block it. (Amended 2026-12-07) a table
// held back only by the term's attribute columns is offered, and picking it releases them in the
// draft; Save grounds the table and releases them in one change. REQ-2382: no picker offers a
// table or column of a system domain.

import { beforeEach, describe, expect, it, vi } from "vitest";
import { fireEvent, render, screen, waitFor, within } from "../test-utils/render";
import i18n from "../i18n";
import type { ClassTable, GlossaryTermDetail } from "../api/glossary";
import type { TermOption } from "../components/admin/termLabel";

const t = i18n.getFixedT("en");

const api = vi.hoisted(() => ({
  classTables: [] as unknown[],
  termTables: [] as { table_id: number }[],
  tagAssignments: [] as unknown[],
}));
const ground = vi.hoisted(() => vi.fn(async () => undefined));
const retypeEdge = vi.hoisted(() => vi.fn(async () => undefined as void));
const move = vi.hoisted(() => vi.fn(async () => ({ source_term_removed: false })));
vi.mock("../api/glossary", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../api/glossary")>()),
  listTermTables: vi.fn(async () => api.termTables),
  listClassTables: vi.fn(async () => api.classTables),
  groundTermTable: ground,
  moveGlossaryRef: move,
  retypeGlossaryEdge: retypeEdge,
}));
vi.mock("../api/actions", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../api/actions")>()),
  fetchActions: vi.fn(async () => ({ functions: [] })),
}));
// REQ-2141 (amended 2026-12-07): the identifier tags the editor reads.
vi.mock("../hooks/useTagQueries", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../hooks/useTagQueries")>()),
  useTagAssignments: () => ({ tagAssignments: api.tagAssignments, loading: false }),
}));
vi.mock("../components/admin/claimColumns", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../components/admin/claimColumns")>()),
  columnTerms: vi.fn(async () => new Map()),
}));
vi.mock("../context/AuthContext", () => ({
  useAuth: () => ({ capabilities: ["glossary_read", "glossary_rw"], actingRoles: "analyst" }),
}));
// events (11) is keyed by event_id; alerts.event_ref (12) is declared many-to-one into it. pets
// (13) has a primary key, an alternate key, a single-column unique constraint, a composite one and
// a name and a colour, neither declared unique. visits (14) names its pet by pet_name. 21-24
// are keyed tables of the system domains, which no picker offers (REQ-2382).
vi.mock("../hooks/useAdminQueries", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../hooks/useAdminQueries")>()),
  useTables: () => ({
    tables: [
      {
        id: 11,
        domainId: "sales",
        tableName: "events",
        draft: false,
        computedColumns: [],
        columns: [{ columnName: "event_id", isPrimaryKey: true }, { columnName: "churn_flag" }],
      },
      {
        id: 12,
        domainId: "sales",
        tableName: "alerts",
        draft: false,
        computedColumns: [],
        columns: [{ columnName: "event_ref" }, { columnName: "note" }],
      },
      {
        id: 13,
        domainId: "sales",
        tableName: "pets",
        draft: false,
        computedColumns: [
          { name: "full_name", expression: "maker || name", dataType: null, piiTerm: null },
          { name: "label", expression: "upper(name)", dataType: null, piiTerm: null },
        ],
        columns: [
          { columnName: "id", isPrimaryKey: true },
          { columnName: "serial", isAlternateKey: true },
          { columnName: "chip" },
          { columnName: "name" },
          { columnName: "colour" },
          { columnName: "maker" },
          { columnName: "model" },
        ],
        uniqueConstraints: [
          { name: "u_chip", columns: ["chip"] },
          { name: "u_pair", columns: ["maker", "model"] },
        ],
      },
      {
        id: 14,
        domainId: "sales",
        tableName: "visits",
        draft: false,
        computedColumns: [],
        columns: [
          { columnName: "id", isPrimaryKey: true },
          { columnName: "pet_name" },
          { columnName: "note" },
        ],
      },
      // dim_pet (15) is a view projecting pets.id unchanged: the server derives its id as a key
      // (REQ-2141 amended 2026-12-07, PROJECTIONS AND DEMO GROUNDING).
      {
        id: 15,
        domainId: "sales",
        tableName: "dim_pet",
        draft: false,
        computedColumns: [],
        viewSql: "SELECT id, name FROM pets",
        columns: [{ columnName: "id", isProjectedKey: true }, { columnName: "name" }],
      },
      // Served by its alias, as its quantity is; its sku has none.
      {
        id: 16,
        domainId: "sales",
        tableName: "get_inventory",
        alias: "inventory",
        draft: false,
        computedColumns: [],
        columns: [
          { columnName: "inv_id", isPrimaryKey: true },
          { columnName: "qty", alias: "quantity" },
          { columnName: "sku" },
        ],
      },
      ...["meta", "ops", "ontology", "entities"].map((domainId, i) => ({
        id: 21 + i,
        domainId,
        tableName: `${domainId}_docs`,
        draft: false,
        computedColumns: [],
        columns: [{ columnName: "doc_id", isPrimaryKey: true }, { columnName: "title" }],
      })),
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
      // Made by the schema build (REQ-2281): it declares no key.
      {
        sourceTableId: 12,
        sourceColumn: "note",
        targetTableId: 11,
        cardinality: "many-to-one",
        viaTableId: null,
        generated: true,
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
  column_alias: null,
  domain_id: "sales",
  text: true,
  edge_kind: "ref" as const,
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
  grounding_metrics: [],
  curatable: true,
  measured_by: [],
  iri: null,
  entity: null,
  can_make_entity: false,
  definition_generated: false,
  table_relationships: [],
  edges_rejected: [],
  edges_out: [],
  edges_in: [],
  experts: [],
});

const renderForm = (
  detail: GlossaryTermDetail,
  others: { options: TermOption[]; classes: number[] } = { options: [], classes: [] },
) =>
  render(
    <TermEditForm
      term={detail}
      otherTermOptions={others.options}
      classTermIds={new Set(others.classes)}
      relTypeOptions={[{ value: "KIND_OF", label: "Kind of" }]}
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
    api.termTables = [];
    api.tagAssignments = [];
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

  it("names tables and columns as SQL serves them: by the alias where one is set", async () => {
    api.classTables = [
      keyed(11),
      keyed(16, [
        { table_id: 16, column_name: "qty" },
        { table_id: 11, column_name: "churn_flag" },
      ]),
    ];
    renderForm(
      term([
        { ...ref(16, "get_inventory", "qty"), alias: "inventory", column_alias: "quantity" },
        ref(11, "events", "churn_flag"),
      ]),
    );
    expect(await screen.findByTestId("glossary-ref-16-qty")).toHaveTextContent(
      "sales.inventory.quantity",
    );
    expect(screen.getByTestId("glossary-ref-11-churn_flag")).toHaveTextContent(
      "sales.events.churn_flag",
    );
    await waitFor(() => expect(screen.getByTestId(SELECT)).toBeEnabled());
    const listbox = await openSelect(SELECT);
    expect(within(listbox).getByText("sales.inventory")).toBeInTheDocument();
    expect(within(listbox).getByText("sales.events")).toBeInTheDocument();
    expect(within(listbox).queryByText("sales.get_inventory")).toBeNull();
    fireEvent.click(screen.getByTestId("glossary-claim-columns"));
    expect(await screen.findByText("sales.inventory.sku")).toBeInTheDocument();
  });

  it("offers to claim the column of a generated relationship: only a declared one makes it a key", async () => {
    api.classTables = [keyed(11), keyed(12)];
    renderForm(term([]));
    await waitFor(() => expect(screen.getByTestId(SELECT)).toBeEnabled());
    const listbox = await openSelect("glossary-claim-columns");
    const option = (label: string) =>
      within(listbox).getByText(label).closest('[role="option"]') as HTMLElement;
    expect(option("sales.alerts.note")).not.toHaveAttribute("data-combobox-disabled");
    expect(option("sales.alerts.event_ref")).toHaveAttribute("data-combobox-disabled");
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
    // (amended 2026-12-07) events is offered too: picking it releases alerts.note
    expect(option("sales.events")).not.toHaveAttribute("data-combobox-disabled");
    expect(
      within(option("sales.events")).getByText(
        t("glossaryTab.groundReleases", { columns: "sales.alerts.note" }),
      ),
    ).toBeInTheDocument();
  });

  it("offers a table to a term holding a value column, saying the pick releases it", async () => {
    api.classTables = [
      keyed(11, [{ table_id: 12, column_name: "note" }]),
      keyed(12, [{ table_id: 12, column_name: "note" }]),
    ];
    renderForm(term([ref(12, "alerts", "note")]));
    await waitFor(() => expect(screen.getByTestId(SELECT)).toBeEnabled());
    const listbox = await openSelect(SELECT);
    const option = within(listbox).getByText("sales.alerts").closest('[role="option"]');
    expect(option).not.toHaveAttribute("data-combobox-disabled");
    expect(
      within(option as HTMLElement).getByText(
        t("glossaryTab.groundReleases", { columns: "sales.alerts.note" }),
      ),
    ).toBeInTheDocument();
  });

  it("releases the value columns a pick needs, and un-picking gives them back", async () => {
    api.classTables = [
      keyed(11, [{ table_id: 12, column_name: "note" }]),
      keyed(12, [{ table_id: 12, column_name: "note" }]),
    ];
    renderForm(term([ref(12, "alerts", "note")]));
    await waitFor(() => expect(screen.getByTestId(SELECT)).toBeEnabled());
    expect(screen.queryByTestId("glossary-released-columns")).toBeNull();
    const listbox = await openSelect(SELECT);
    fireEvent.click(within(listbox).getByText("sales.alerts"));
    const alert = await screen.findByTestId("glossary-released-columns");
    expect(within(alert).getByTestId("glossary-released-12-note")).toHaveTextContent(
      "sales.alerts.note",
    );
    // the released column keeps its Move to term select, to send it elsewhere instead
    expect(screen.getByTestId("glossary-move-select-12-note")).toBeInTheDocument();
    fireEvent.click(within(listbox).getByText("sales.alerts"));
    await waitFor(() => expect(screen.queryByTestId("glossary-released-columns")).toBeNull());
  });

  it("saves the table and the columns it releases as one grounding", async () => {
    ground.mockClear();
    api.classTables = [
      keyed(11, [{ table_id: 12, column_name: "note" }]),
      keyed(12, [{ table_id: 12, column_name: "note" }]),
    ];
    renderForm(term([ref(12, "alerts", "note")]));
    await waitFor(() => expect(screen.getByTestId(SELECT)).toBeEnabled());
    const listbox = await openSelect(SELECT);
    fireEvent.click(within(listbox).getByText("sales.events"));
    await screen.findByTestId("glossary-released-columns");
    fireEvent.click(screen.getByTestId("glossary-edit-save"));
    await waitFor(() =>
      expect(ground).toHaveBeenCalledWith(
        1,
        11,
        [{ table_id: 12, column_name: "note" }],
        undefined,
      ),
    );
    expect(ground).toHaveBeenCalledTimes(1);
  });

  it("never releases a key: a table a key column holds back stays disabled", async () => {
    // events.event_id is events' key: it comes with events' Class, so alerts is not offered
    api.classTables = [keyed(11), keyed(12, [{ table_id: 11, column_name: "event_id" }])];
    renderForm(term([ref(11, "events", "event_id")]));
    await waitFor(() => expect(screen.getByTestId(SELECT)).toBeEnabled());
    const listbox = await openSelect(SELECT);
    const option = within(listbox).getByText("sales.alerts").closest('[role="option"]');
    expect(option).toHaveAttribute("data-combobox-disabled");
    expect(
      within(listbox).getByText(
        t("glossaryTab.groundBlocked", { columns: "sales.events.event_id" }),
      ),
    ).toBeInTheDocument();
  });

  it("offers a key column disabled in Claim columns", async () => {
    api.classTables = [keyed(11), keyed(12)];
    renderForm(term([]));
    await waitFor(() => expect(screen.getByTestId(SELECT)).toBeEnabled());
    const listbox = await openSelect("glossary-claim-columns");
    const option = (label: string) =>
      within(listbox).getByText(label).closest('[role="option"]') as HTMLElement;
    expect(option("sales.events.event_id")).toHaveAttribute("data-combobox-disabled");
    expect(option("sales.events.churn_flag")).not.toHaveAttribute("data-combobox-disabled");
  });

  it("offers no table or column of a system domain (REQ-2382)", async () => {
    api.classTables = [keyed(11), keyed(12), keyed(21), keyed(22), keyed(23), keyed(24)];
    renderForm(term([]));
    await waitFor(() => expect(screen.getByTestId(SELECT)).toBeEnabled());
    const system = /^(meta|ops|ontology|entities)\./;
    const labels = (box: HTMLElement) =>
      [...box.querySelectorAll('[role="option"]')].map((o) => o.textContent ?? "");
    const tables = labels(await openSelect(SELECT));
    expect(tables.some((l) => l.startsWith("sales.events"))).toBe(true);
    expect(tables.filter((l) => system.test(l))).toEqual([]);
    const columns = labels(await openSelect("glossary-claim-columns"));
    expect(columns.some((l) => l.startsWith("sales.alerts.note"))).toBe(true);
    expect(columns.filter((l) => system.test(l))).toEqual([]);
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

  describe("a class holds its tables' identifiers (REQ-2141 amended 2026-12-07)", () => {
    const pets = (columns: string[]) => term(columns.map((c) => ref(13, "pets", c)));
    const identifierTag = (columnName: string, tableId = 13) => ({
      tagId: "identifier",
      objectType: "column",
      tableId,
      columnName,
    });

    it("shows each key and identifier-tagged column by its kind, a key with no Move select", async () => {
      api.termTables = [{ table_id: 13 }];
      api.classTables = [keyed(13)];
      api.tagAssignments = [identifierTag("name")];
      renderForm(pets(["id", "serial", "chip", "name", "maker"]));
      await screen.findByTestId("glossary-key-ref-13:name");
      const kind = (column: string) => screen.getByTestId(`glossary-key-ref-13:${column}`);
      expect(kind("id")).toHaveTextContent(t("glossaryTab.keyColumn"));
      expect(kind("serial")).toHaveTextContent(t("glossaryTab.keyColumn"));
      expect(kind("chip")).toHaveTextContent(t("glossaryTab.keyColumn"));
      expect(kind("name")).toHaveTextContent(t("glossaryTab.identifierColumn"));
      for (const column of ["id", "serial", "chip"])
        expect(screen.queryByTestId(`glossary-move-select-13-${column}`)).toBeNull();
      // an identifier moves, to a class only
      expect(screen.getByTestId("glossary-move-select-13-name")).toBeInTheDocument();
      // a composite unique constraint makes none of its columns a key
      expect(screen.getByTestId("glossary-move-select-13-maker")).toBeInTheDocument();
    });

    it("shows a view's projected key as a key, as its table's key shows (dim_pet.id from pets.id)", async () => {
      api.termTables = [{ table_id: 13 }, { table_id: 15 }];
      api.classTables = [keyed(13), keyed(15)];
      renderForm(term([ref(13, "pets", "id"), ref(15, "dim_pet", "id")]));
      await screen.findByTestId("glossary-key-ref-15:id");
      expect(screen.getByTestId("glossary-key-ref-13:id")).toHaveTextContent(
        t("glossaryTab.keyColumn"),
      );
      expect(screen.getByTestId("glossary-key-ref-15:id")).toHaveTextContent(
        t("glossaryTab.keyColumn"),
      );
      expect(screen.queryByTestId("glossary-move-select-15-id")).toBeNull();
      // the view's other columns are ordinary columns
      expect(screen.queryByTestId("glossary-key-ref-15:name")).toBeNull();
    });

    it("says on the class that keys and identifiers follow from its tables", async () => {
      api.termTables = [{ table_id: 13 }];
      api.classTables = [keyed(13)];
      renderForm(pets(["id"]));
      expect(await screen.findByTestId("glossary-class-keys")).toHaveTextContent(
        t("glossaryTab.classKeys"),
      );
      expect(t("glossaryTab.classKeys")).toMatch(/identifier/i);
    });

    it("makes an untagged name an ordinary column, moved like any other", async () => {
      api.termTables = [{ table_id: 13 }];
      api.classTables = [keyed(13)];
      renderForm(pets(["id", "name"]));
      expect(await screen.findByTestId("glossary-move-select-13-name")).toBeInTheDocument();
      expect(screen.queryByTestId("glossary-key-ref-13:name")).toBeNull();
    });

    it("offers an identifier-tagged column disabled in Claim columns", async () => {
      api.classTables = [keyed(13)];
      api.tagAssignments = [identifierTag("name")];
      renderForm(term([]));
      await screen.findByTestId("glossary-claim-columns");
      const listbox = await openSelect("glossary-claim-columns");
      const option = (label: string) =>
        within(listbox).getByText(label).closest('[role="option"]') as HTMLElement;
      for (const column of ["name", "serial", "chip"])
        expect(option(`sales.pets.${column}`)).toHaveAttribute("data-combobox-disabled");
      expect(option("sales.pets.colour")).not.toHaveAttribute("data-combobox-disabled");
    });
  });

  describe("an identifier of another table is a ref to the class (REQ-2141 amended 2026-12-07)", () => {
    const identifierTag = (tableId: number, columnName: string) => ({
      tagId: "identifier",
      objectType: "column",
      tableId,
      columnName,
    });
    const option = (id: number, name: string): TermOption => ({
      value: String(id),
      label: name,
      name,
      domains: [],
    });
    // "owner" is a class term, "colour" a property term
    const others = { options: [option(2, "owner"), option(3, "colour")], classes: [2] };
    const pet = () =>
      term([ref(13, "pets", "id"), ref(13, "pets", "name"), ref(14, "visits", "pet_name")]);

    beforeEach(() => {
      api.termTables = [{ table_id: 13 }];
      api.classTables = [keyed(13)];
      api.tagAssignments = [identifierTag(13, "name"), identifierTag(14, "pet_name")];
    });

    it("labels a key, an own identifier and an identifier ref", async () => {
      renderForm(pet(), others);
      await screen.findByTestId("glossary-key-ref-14:pet_name");
      const kind = (key: string) => screen.getByTestId(`glossary-key-ref-${key}`);
      expect(kind("13:id")).toHaveTextContent(t("glossaryTab.keyColumn"));
      expect(kind("13:name")).toHaveTextContent(t("glossaryTab.identifierColumn"));
      expect(kind("14:pet_name")).toHaveTextContent(t("glossaryTab.identifierRefColumn"));
      expect(t("glossaryTab.identifierRefColumn")).toBe("Identifier ref");
    });

    it("offers only class terms as an identifier's Move to term targets", async () => {
      renderForm(pet(), others);
      await screen.findByTestId("glossary-move-select-14-pet_name");
      const listbox = await openSelect("glossary-move-select-14-pet_name");
      const labels = [...listbox.querySelectorAll('[role="option"]')].map((o) => o.textContent);
      expect(labels).toEqual(["owner"]);
      expect(screen.queryByTestId("glossary-move-select-13-id")).toBeNull();
    });

    it("offers the identifier-tagged columns of any non-system table to claim", async () => {
      api.tagAssignments = [
        identifierTag(13, "name"),
        identifierTag(14, "pet_name"),
        identifierTag(21, "title"), // a system domain's: never offered (REQ-2382)
      ];
      move.mockClear();
      renderForm(term([ref(13, "pets", "id")]), others);
      await screen.findByTestId("glossary-claim-identifiers");
      const listbox = await openSelect("glossary-claim-identifiers");
      const options = [...listbox.querySelectorAll('[role="option"]')].map((o) => o.textContent);
      expect(options).toEqual([
        `sales.pets.name${t("glossaryTab.identifierColumn")}`,
        `sales.visits.pet_name${t("glossaryTab.identifierRefColumn")}`,
      ]);
      fireEvent.click(within(listbox).getByText("sales.visits.pet_name"));
      // a claimed identifier blocks none of the class's tables
      await waitFor(() => expect(screen.getByTestId(SELECT)).toBeEnabled());
      fireEvent.click(screen.getByTestId("glossary-edit-save"));
      await waitFor(() =>
        expect(move).toHaveBeenCalledWith({ table_id: 14, column_name: "pet_name", to_term_id: 1 }),
      );
    });

    it("offers a tagged computed column to claim, and no untagged one (REQ-2378)", async () => {
      api.tagAssignments = [identifierTag(13, "full_name")];
      move.mockClear();
      renderForm(term([ref(13, "pets", "id")]), others);
      await screen.findByTestId("glossary-claim-identifiers");
      const listbox = await openSelect("glossary-claim-identifiers");
      const options = [...listbox.querySelectorAll('[role="option"]')].map((o) => o.textContent);
      expect(options).toEqual([`sales.pets.full_name${t("glossaryTab.identifierColumn")}`]);
      fireEvent.click(within(listbox).getByText("sales.pets.full_name"));
      fireEvent.click(screen.getByTestId("glossary-edit-save"));
      await waitFor(() =>
        expect(move).toHaveBeenCalledWith({
          table_id: 13,
          column_name: "full_name",
          to_term_id: 1,
        }),
      );
    });

    it("offers an untagged computed column to a property term (REQ-2378)", async () => {
      api.termTables = [];
      renderForm(term([]), others);
      await screen.findByTestId("glossary-claim-columns");
      const listbox = await openSelect("glossary-claim-columns");
      expect(within(listbox).getByText("sales.pets.label")).toBeInTheDocument();
    });

    it("offers no identifier to claim on a term that is no class", async () => {
      api.termTables = [];
      renderForm(term([]), others);
      await screen.findByTestId("glossary-claim-columns");
      expect(screen.queryByTestId("glossary-claim-identifiers")).toBeNull();
    });
  });
});

// REQ-2367 (amended 2026-12-24): a term's relationships page, and a refused Save opens the page of
// the relationship it was refused over, its edit still in it.
describe("a Save refused over a relationship on another page", () => {
  it("opens that relationship's page", async () => {
    retypeEdge.mockRejectedValue(new Error("type refused"));
    renderForm({
      ...term([]),
      edges_out: Array.from({ length: 150 }, (_, i) => ({
        term_id: 100 + i,
        rel_type: "PART_OF" as const,
        status: "confirmed" as const,
        name: `Term ${i}`,
        domains: [],
      })),
    });
    const page = async (n: number) =>
      fireEvent.click(
        within(await screen.findByTestId("glossary-relationships-pager")).getByRole("button", {
          name: String(n),
        }),
      );
    await page(3);
    fireEvent.click(screen.getByTestId("glossary-edge-out-rel-220"));
    fireEvent.click(within(await screen.findByRole("listbox")).getByText("Kind of"));
    await page(1);
    expect(screen.queryByTestId("glossary-edge-out-220-KIND_OF")).toBeNull();
    fireEvent.click(screen.getByTestId("glossary-edit-save"));
    expect(await screen.findByTestId("glossary-edge-out-220-KIND_OF")).toBeInTheDocument();
    expect(retypeEdge).toHaveBeenCalledWith(1, 220, "PART_OF", "KIND_OF");
    expect(screen.getByTestId("glossary-edit-refused-relationships")).toHaveTextContent(
      "type refused",
    );
  });
});
