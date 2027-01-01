// Copyright (c) 2026 Kenneth Stott
// Canary: 7c3f2a95-1e6d-4b80-a4c9-d52e8f10b6a3
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-1944: a governance-only viewer of a table opens its editor (how its columns are hidden) and
// previews it, but is not offered the table editor's acts -- deploy, profile, delete.

import { describe, it, expect, vi } from "vitest";
// REQ-2277 rule 6: names link to their panels for a viewer who opens them (EntityLink).
vi.mock("../../../context/AuthContext", () => ({
  useAuth: () => ({
    capabilities: ["access_config", "org_settings", "source_registration", "table_registration"],
  }),
}));
import { fireEvent, render, screen, waitFor, within } from "../../../test-utils/render";
// The glossary terms that name the table's columns, as the server answers: one rooted term, and an
// abstract one reachable from it (which names no column).
// The table's class term reads the meta domain as the user: its own tests (termGrounding) hold it.
vi.mock("../TableClassTerm", () => ({ TableClassTerm: () => <span>class term</span> }));
vi.mock("../../../api/glossary", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../../../api/glossary")>()),
  fetchRelatedGlossaryTerms: vi.fn(async () => [
    { id: 1, name: "Customer", definition: null, is_abstract: false, live: true, domains: [] },
    { id: 2, name: "Revenue", definition: null, is_abstract: true, live: true, domains: [] },
  ]),
}));
// The relationships a person made: the server's `relationships` read, which leaves out the system's
// own. The `relationships` prop is what the page read with them (`allRelationships`).
const PERSONS: { ids: number[] } = { ids: [] };
vi.mock("../../../hooks/useAdminQueries", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../../../hooks/useAdminQueries")>()),
  useRelationships: () => ({
    relationships: PERSONS.ids.map((id) => ({ id })),
    loading: false,
    error: undefined,
    refetch: vi.fn(),
  }),
}));
import { TableReadView } from "../TableReadView";
import type { Relationship } from "../../../types/admin";
import type { RegisteredTable } from "../../../types/admin";

function makeTable(overrides: Partial<RegisteredTable> = {}): RegisteredTable {
  return {
    id: 2,
    version: 1,
    sourceId: "wh",
    domainId: "sales",
    schemaName: "public",
    tableName: "orders",
    alias: null,
    sqlSchema: null,
    sqlName: null,
    description: null,
    registeredAt: "2026-11-01T00:00:00+00:00",
    cacheTtl: null,
    roleTtl: [],
    rootFields: { selectByPk: null, selectAggregate: null },
    pagingKind: null,
    pagination: null,
    pagingCeilingRows: null,
    replicate: null,
    region: null,
    withdrawn: false,
    sourceWithdrawn: false,
    rowMaterialize: false,
    loadProtected: null,
    offPeakWindow: null,
    offPeakTz: null,
    refreshPolicySummary: null,
    gqlNamingConvention: null,
    watermarkColumn: null,
    changeSignal: null,
    probeQuery: null,
    probeType: null,
    freshnessCommand: null,
    freshnessUnknown: null,
    columns: [],
    implicitMeasures: [],
    implicitDimensions: [],
    derivedTags: [],
    apiEndpoint: null,
    apiEndpointError: null,
    viewSql: null,
    dqContract: null,
    materialize: false,
    mvRefreshInterval: 300,
    mvDebounceQuiet: 0,
    mvDebounceMaxDelay: 5,
    pushDebounceQuiet: 0,
    pushDebounceMaxDelay: 5,
    mvConsistency: "shared",
    mvPreprocess: null,
    mvHoldOnFailingChecks: false,
    mdmMapping: false,
    businessKey: [],
    validTime: null,
    recordedTime: null,
    mvPersist: "replace",
    mvPrimaryKey: [],
    mvIncremental: false,
    mvRebuildEvery: null,
    incrementalOption: { available: true, code: null, reason: null },
    mvCalendar: null,
    mvGrain: null,
    mvAllowedLateness: 0,
    mvExpectedEvents: null,
    mvBusinessDayGrain: false,
    productIds: [],
    enableAggregates: false,
    enableGroupBy: false,
    approvalHook: false,
    canDeployToDb: false,
    writeOps: ["delete", "insert", "update"],
    live: null,
    writeGrants: [],
    uniqueConstraints: [],
    computedColumns: [],
    graphqlFieldName: null,
    timeTravel: null,
    dqDataset: null,
    qualityCheckers: [],
    ...overrides,
  };
}

const TABLE = makeTable({ id: 7, sourceId: "pg", canDeployToDb: true });

function renderView(hidingOnly: boolean, shown: RegisteredTable = TABLE, acts = {}) {
  render(
    <TableReadView
      t={shown}
      hidingOnly={hidingOnly}
      dataProducts={[]}
      navigate={vi.fn()}
      viewsOnly={false}
      deploying={{}}
      setDeploying={vi.fn()}
      deployMsg={{}}
      setDeployMsg={vi.fn()}
      tableProfiles={{}}
      deployViewToDb={vi.fn()}
      reload={vi.fn()}
      startEditing={vi.fn()}
      handleDelete={vi.fn()}
      onWithdraw={vi.fn()}
      onPutBack={vi.fn()}
      putBackRegions={null}
      handleProfile={vi.fn()}
      onPreview={vi.fn()}
      relationships={[]}
      actingRole={null}
      roles={[]}
      {...acts}
    />,
  );
}

describe("TableReadView for a governance-only viewer (REQ-1944)", () => {
  it("offers the editor and the preview, not deploy, profile or delete", () => {
    renderView(true);
    expect(screen.getByTestId("table-read-view-edit")).toBeInTheDocument();
    expect(screen.getByTestId("table-read-view-preview")).toBeInTheDocument();
    expect(screen.queryByTestId("table-read-view-deploy")).not.toBeInTheDocument();
    expect(screen.queryByTestId("table-read-view-profile")).not.toBeInTheDocument();
    expect(screen.queryByTestId("table-read-view-delete")).not.toBeInTheDocument();
  });

  it("offers a table editor every act", () => {
    renderView(false);
    expect(screen.getByTestId("table-read-view-deploy")).toBeInTheDocument();
    expect(screen.getByTestId("table-read-view-profile")).toBeInTheDocument();
    expect(screen.getByTestId("table-read-view-delete")).toBeInTheDocument();
  });
});

// #204: a table with a required parameter keeps both buttons. Each hands the table on to what
// asks for the required values first (the preview's own form; the dialog Profile opens).
describe("TableReadView for a table with a required parameter", () => {
  const argument = {
    id: 1,
    columnName: "_nf_owner",
    visibleTo: [],
    masks: [],
    scope: "domain",
    nativeFilterType: "query_param",
    nativeFilterRequired: true,
  } as unknown as RegisteredTable["columns"][number];
  const needing = makeTable({ id: 9, sourceId: "gh", columns: [argument] });

  it("offers Preview and Profile for a remote GraphQL table's required argument", () => {
    const onPreview = vi.fn();
    const handleProfile = vi.fn();
    renderView(false, needing, { onPreview, handleProfile });
    fireEvent.click(screen.getByTestId("table-read-view-preview"));
    fireEvent.click(screen.getByTestId("table-read-view-profile"));
    expect(onPreview).toHaveBeenCalledWith(needing);
    expect(handleProfile).toHaveBeenCalledWith(9);
  });
});

// REQ-1986: the Columns tab lists a table's data columns first, then its parameters apart under a
// Parameters heading, each by the name a caller gives it (without `_nf_`).
describe("TableReadView's Columns tab for a parameterized table", () => {
  const column = (id: number, columnName: string, nativeFilterType: string | null) =>
    ({
      id,
      columnName,
      computedSqlAlias: columnName,
      visibleTo: [],
      masks: [],
      scope: "domain",
      dataType: "text",
      nativeFilterType,
      nativeFilterRequired: nativeFilterType ? false : null,
    }) as unknown as RegisteredTable["columns"][number];
  const repos = makeTable({
    id: 11,
    sourceId: "gh",
    tableName: "repos",
    columns: [
      column(1, "_nf_owner", "path_param"),
      column(2, "name", null),
      column(3, "stars", null),
    ],
  });

  it("lists the data columns, then the parameters under their own heading", () => {
    renderView(false, repos, { section: "columns", onSectionChange: vi.fn() });
    const rows = within(screen.getByTestId("table-section-columns-panel"))
      .getAllByRole("row")
      .map((r) => r.getAttribute("data-testid"))
      .filter(Boolean);
    expect(rows).toEqual([
      "table-read-column-name",
      "table-read-column-stars",
      "table-read-parameters-heading",
      "table-read-column-_nf_owner",
    ]);
    expect(screen.getByTestId("table-read-parameters-heading")).toHaveTextContent("Parameters");
    const owner = screen.getByTestId("table-read-column-_nf_owner");
    // Named as a caller gives it; its SQL alias (the naming tab's next cell) stays the column's.
    expect(owner.querySelector("td code")).toHaveTextContent(/^owner$/);
  });

  it("has no Parameters heading for a table without parameters", () => {
    renderView(false, makeTable({ id: 12, columns: [column(2, "name", null)] }), {
      section: "columns",
      onSectionChange: vi.fn(),
    });
    expect(screen.getByTestId("table-read-column-name")).toBeInTheDocument();
    expect(screen.queryByTestId("table-read-parameters-heading")).toBeNull();
  });
});

// REQ-1921: there is no draft state: the read view offers no control to set or clear it, and
// marks a withdrawn table instead.
describe("TableReadView and a draft", () => {
  it.each([true, false])("offers no control to set or clear draft (withdrawn: %s)", (withdrawn) => {
    renderView(false, makeTable({ id: 7, withdrawn }));
    expect(screen.queryByTestId("table-read-view-draft")).not.toBeInTheDocument();
    expect(screen.queryByLabelText("Draft")).not.toBeInTheDocument();
  });

  it("says a withdrawn table is read by no role, and keeps Preview and Profile offered", () => {
    renderView(false, makeTable({ id: 7, withdrawn: true }));
    expect(screen.getByTestId("table-read-view-withdrawn-note")).toHaveTextContent(
      "Withdrawn: no role reads this table until it is put back. Its preview still reads it.",
    );
    expect(screen.getByTestId("table-read-view-preview")).toBeEnabled();
    expect(screen.getByTestId("table-read-view-profile")).toBeEnabled();
  });

  it("says nothing of withdrawal on a table in production", () => {
    renderView(false, makeTable({ id: 7 }));
    expect(screen.queryByTestId("table-read-view-withdrawn-note")).not.toBeInTheDocument();
  });
});

// REQ-1921: Withdraw among the table's actions, confirmed naming what stops; Put back once withdrawn.
describe("TableReadView — Withdraw and Put back", () => {
  it("withdraws the table once confirmed, the confirmation naming what stops", async () => {
    const onWithdraw = vi.fn().mockResolvedValue(undefined);
    renderView(false, TABLE, { onWithdraw });
    fireEvent.click(screen.getByTestId("table-read-view-withdraw"));
    const dialog = await screen.findByRole("dialog");
    expect(dialog).toHaveTextContent("Withdraw orders?");
    expect(dialog).toHaveTextContent(
      "No role reads it on any front door, no engine attaches it, and its replica is removed.",
    );
    fireEvent.click(screen.getByTestId("table-read-view-confirm-dialog-confirm"));
    await waitFor(() => expect(onWithdraw).toHaveBeenCalledWith(7));
    expect(screen.queryByTestId("table-read-view-put-back")).not.toBeInTheDocument();
  });

  it("puts a withdrawn table back, and says it is withdrawn", async () => {
    const onPutBack = vi.fn().mockResolvedValue(undefined);
    renderView(false, makeTable({ id: 7, withdrawn: true }), { onPutBack });
    expect(screen.queryByTestId("table-read-view-withdraw")).not.toBeInTheDocument();
    fireEvent.click(screen.getByTestId("table-read-view-put-back"));
    await waitFor(() => expect(onPutBack).toHaveBeenCalledWith(7, null));
  });

  it("names the withdrawn source of a table withdrawn through it, and still offers Withdraw", () => {
    renderView(false, makeTable({ id: 7, sourceId: "pg", sourceWithdrawn: true }));
    expect(screen.getByTestId("table-read-view-withdrawn-note")).toHaveTextContent(
      "Its source pg is withdrawn: no role reads this table until the source is put back.",
    );
    expect(screen.getByTestId("table-read-view-withdraw")).toBeInTheDocument();
  });

  it("is not offered to a governance-only viewer", () => {
    renderView(true);
    expect(screen.queryByTestId("table-read-view-withdraw")).not.toBeInTheDocument();
    expect(screen.queryByTestId("table-read-view-put-back")).not.toBeInTheDocument();
  });
});

describe("TableReadView — a column's test data is the last tab", () => {
  const COLUMN = {
    id: 1,
    columnName: "email",
    visibleTo: [],
    masks: [],
    isPrimaryKey: false,
  };
  const withColumns = (...columns: object[]) =>
    makeTable({ id: 7, columns: columns as RegisteredTable["columns"] });

  it("shows the same five topics as the editor, the column's name first on each", () => {
    renderView(
      false,
      withColumns({ ...COLUMN, fake: "email()", syntheticRule: "sql_group(1)", fakeStable: true }),
    );
    fireEvent.click(screen.getByTestId("table-section-columns"));
    const topics = within(screen.getByRole("tablist", { name: "Column attributes" }));
    expect(topics.getAllByRole("tab").map((tab) => tab.textContent)).toEqual([
      "Naming",
      "Type and keys",
      "Read access",
      "Writes",
      "Testing",
    ]);
    fireEvent.click(screen.getByTestId("column-tab-testing"));
    const headers = screen.getAllByRole("columnheader").map((h) => h.textContent);
    expect(headers).toEqual(["Column", "Fake", "Synthetic rule", "Stable"]);
    expect(screen.getByTestId("read-fake-email")).toHaveTextContent("email()");
    expect(screen.getByTestId("read-rule-email")).toHaveTextContent("sql_group(1)");
    expect(
      screen.getByTestId("read-fake-email").closest("tr")!.querySelector("td"),
    ).toHaveTextContent("email");
  });

  it("says a column with no fake shows its real value, and marks a pii column with none", () => {
    renderView(false, withColumns({ ...COLUMN, isPii: true }));
    fireEvent.click(screen.getByTestId("table-section-columns"));
    fireEvent.click(screen.getByTestId("column-tab-testing"));
    expect(screen.getByTestId("read-fake-email")).toHaveTextContent("real value");
    expect(screen.getByTestId("read-fake-email")).toHaveTextContent("pii, no fake");
  });

  it("is not offered to a caller who may change only how columns are hidden", () => {
    renderView(true, withColumns(COLUMN));
    fireEvent.click(screen.getByTestId("table-section-columns"));
    expect(screen.queryByTestId("column-tab-testing")).toBeNull();
    expect(screen.getByTestId("column-tab-access")).toBeInTheDocument();
  });
});

describe("TableReadView — the table's seven sections", () => {
  const rel = (id: number, source: string, target: string, sourceTableId: number) =>
    ({
      id,
      sourceTableId,
      targetTableId: sourceTableId === 7 ? 9 : 7,
      sourceTableName: source,
      targetTableName: target,
      sourceColumn: "customer_id",
      targetColumn: "id",
    }) as unknown as Relationship;

  it("shows the same seven sections as the edit form, Identity first", () => {
    renderView(false, makeTable({ id: 7 }));
    const sections = within(screen.getByRole("tablist", { name: "Table sections" }));
    expect(sections.getAllByRole("tab").map((tab) => tab.textContent)).toEqual([
      "Identity",
      "Associations",
      "Load and timeliness",
      "API",
      "Quality",
      "Columns",
      "Access",
    ]);
    expect(screen.getByTestId("table-identity")).toHaveTextContent("orders");
  });

  it("lists the relationships the table takes part in and the terms that name its columns", async () => {
    PERSONS.ids = [1, 2];
    renderView(false, makeTable({ id: 7 }), {
      relationships: [rel(1, "orders", "customers", 7), rel(2, "returns", "orders", 9)],
    });
    fireEvent.click(screen.getByTestId("table-section-associations"));
    expect(screen.getByTestId("table-association-relationship-1")).toHaveTextContent(
      "orders.customer_id → customers.id",
    );
    expect(screen.getByTestId("table-association-relationship-2")).toHaveAttribute(
      "href",
      "/relationships?relationship=2&search=returns",
    );
    expect(await screen.findByText("Customer")).toBeInTheDocument();
    expect(screen.getByTestId("table-associations-terms")).not.toHaveTextContent("Revenue");
  });

  it("leaves out the system's own relationships, listing only a person's beside them", () => {
    PERSONS.ids = [1];
    renderView(false, makeTable({ id: 7 }), {
      relationships: [rel(1, "orders", "customers", 7), rel(2, "orders", "registered_tables", 7)],
    });
    fireEvent.click(screen.getByTestId("table-section-associations"));
    expect(screen.getByTestId("table-association-relationship-1")).toBeInTheDocument();
    expect(screen.queryByTestId("table-association-relationship-2")).toBeNull();
  });

  it("says no relationship when the table's only ones are the system's", () => {
    PERSONS.ids = [];
    renderView(false, makeTable({ id: 7 }), {
      relationships: [rel(2, "orders", "registered_tables", 7)],
    });
    fireEvent.click(screen.getByTestId("table-section-associations"));
    expect(screen.getByTestId("table-associations-relationships")).toHaveTextContent(
      "This table takes part in no relationship",
    );
  });

  it("says when the table takes part in no relationship", () => {
    PERSONS.ids = [];
    renderView(false, makeTable({ id: 7 }));
    fireEvent.click(screen.getByTestId("table-section-associations"));
    expect(screen.getByTestId("table-associations-relationships")).toHaveTextContent(
      "This table takes part in no relationship",
    );
  });

  it("goes to Quality when the table is profiled, where the profile lands", () => {
    renderView(false, makeTable({ id: 7 }), { handleProfile: vi.fn() });
    fireEvent.click(screen.getByTestId("table-read-view-profile"));
    expect(screen.getByTestId("table-section-quality")).toHaveAttribute("aria-selected", "true");
    expect(screen.getByTestId("table-quality")).toBeInTheDocument();
  });
});

describe("TableReadView — Invalidate Cache in the head", () => {
  it("is offered as an icon action, named by the label, when the page gives it", async () => {
    const onInvalidateCache = vi.fn();
    renderView(false, makeTable({ id: 7 }), { onInvalidateCache });
    const action = screen.getByRole("button", { name: "Invalidate Cache" });
    expect(action).toBe(screen.getByTestId("table-read-view-invalidate-cache"));
    fireEvent.click(action);
    expect(onInvalidateCache).toHaveBeenCalledWith(7);
  });

  it("is dimmed while the cache is being dropped", () => {
    renderView(false, makeTable({ id: 7 }), { onInvalidateCache: vi.fn(), invalidating: true });
    expect(screen.getByTestId("table-read-view-invalidate-cache")).toBeDisabled();
  });

  it("is not there for a table with no cache to drop", () => {
    renderView(false, makeTable({ id: 7 }));
    expect(screen.queryByTestId("table-read-view-invalidate-cache")).toBeNull();
  });
});

describe("TableReadView — Load and timeliness shows every stored setting", () => {
  it("lists paging, the off-peak window, incremental reload and live delivery, read-only", () => {
    renderView(
      false,
      makeTable({
        id: 7,
        pagingKind: "endpoint",
        pagination: {
          type: "offset",
          cursorField: null,
          cursorParam: null,
          pageParam: "offset",
          pageSizeParam: "limit",
          pageSize: 100,
          maxPages: 50,
          maxRows: null,
          rowsField: null,
        },
        loadProtected: true,
        offPeakWindow: "22:00-06:00",
        offPeakTz: "Europe/London",
        delta: {
          apply: "upsert",
          deletes: "none",
          tombstoneColumn: null,
          rebuildEvery: 86400,
          query: null,
        },
        live: {
          queryId: null,
          watermarkColumn: "updated_at",
          pollInterval: 30,
          strategy: "poll",
          kafka: null,
          outputs: [
            {
              type: "kafka",
              topic: "orders.changes",
              keyColumn: "id",
              bootstrapServers: "kafka:9092",
            },
          ],
        },
      } as Partial<RegisteredTable>),
    );
    fireEvent.click(screen.getByTestId("table-section-load"));
    const load = screen.getByTestId("table-load");
    for (const text of [
      "Offset and limit",
      "22:00",
      "06:00",
      "Europe/London",
      "86400",
      "updated_at",
      "orders.changes",
      "kafka:9092",
    ])
      expect(load).toHaveTextContent(text);
    // Nothing stored reads as the one empty mark, not as a missing row.
    expect(within(load).getByText("Rows are under").nextElementSibling).toHaveTextContent("—");
  });
});

describe("TableReadView — Preview, Profile and Policies are icon actions in the head", () => {
  it("names each by its word, shows no word, and keeps what it does", () => {
    const onPreview = vi.fn();
    const handleProfile = vi.fn();
    const navigate = vi.fn();
    renderView(false, makeTable({ id: 7 }), { onPreview, handleProfile, navigate });
    for (const [name, testId] of [
      ["Preview", "table-read-view-preview"],
      ["Profile", "table-read-view-profile"],
      ["Policies", "table-read-view-policies"],
    ]) {
      const action = screen.getByRole("button", { name });
      expect(action).toBe(screen.getByTestId(testId));
      expect(action).toHaveTextContent("");
    }
    fireEvent.click(screen.getByRole("button", { name: "Preview" }));
    fireEvent.click(screen.getByRole("button", { name: "Profile" }));
    fireEvent.click(screen.getByRole("button", { name: "Policies" }));
    expect(onPreview).toHaveBeenCalledTimes(1);
    expect(handleProfile).toHaveBeenCalledWith(7);
    expect(navigate).toHaveBeenCalledWith("/security/rls", { state: { tableFilter: "orders" } });
  });
});

describe("TableReadView — Query shows every stored setting", () => {
  it("lists the write grants on the Columns Write grants tab", () => {
    renderView(
      false,
      makeTable({
        id: 7,
        writeGrants: [
          {
            role: "clerk",
            operation: "update",
            columns: ["status"],
            rows: "status = 'placed'",
            check: null,
            presets: [{ column: "updated_at", source: "now", name: null, value: null }],
          },
        ],
      } as Partial<RegisteredTable>),
    );
    fireEvent.click(screen.getByTestId("table-section-columns"));
    fireEvent.click(screen.getByTestId("column-tab-writeGrants"));
    const grants = screen.getByTestId("write-grants-read");
    for (const text of [
      "clerk",
      "Update",
      "status = 'placed'",
      "updated_at to the time of the write",
    ])
      expect(grants).toHaveTextContent(text);
  });

  it("lists a metric view's parts", () => {
    renderView(
      false,
      makeTable({
        id: 7,
        viewSql: "SELECT 1",
        viewMetrics: { metrics: ["revenue"], dimensions: ["region"], filters: ["year = 2026"] },
      } as Partial<RegisteredTable>),
    );
    fireEvent.click(screen.getByTestId("table-section-query"));
    const query = screen.getByTestId("table-query");
    for (const text of ["revenue", "region", "year = 2026"]) expect(query).toHaveTextContent(text);
  });
});

// A graph's column links to its row: the Columns section opens on the table, the column's row
// marked and scrolled to.
describe("TableReadView opened on a column", () => {
  it("marks the named column's row and scrolls it into view", () => {
    const column = (name: string) =>
      ({
        id: name.length,
        columnName: name,
        visibleTo: [],
        masks: [],
        scope: "domain",
      }) as unknown as RegisteredTable["columns"][number];
    const scrolled = vi.fn();
    Element.prototype.scrollIntoView = scrolled;
    renderView(false, makeTable({ id: 7, columns: [column("id"), column("email")] }), {
      // The page holds the section: a link sets it to Columns.
      section: "columns",
      onSectionChange: vi.fn(),
      column: "email",
    });
    const row = screen.getByTestId("table-read-column-email");
    expect(row).toHaveAttribute("data-linked", "true");
    expect(row).toHaveClass("row-selected");
    expect(screen.getByTestId("table-read-column-id")).not.toHaveAttribute("data-linked");
    expect(scrolled).toHaveBeenCalledWith({ block: "center" });
    expect(scrolled.mock.contexts[0]).toBe(row);
  });
});
