// Copyright (c) 2026 Kenneth Stott
// Canary: 63e0b4fa-1d97-4c52-8ab6-c5f72e98d014
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2450 (amended 2026-12-23): the record view's parts, top down, and the Records tab that opens
// it -- the counts before a search, the record chosen named in the address, Back to the search.

import { beforeEach, describe, expect, it, vi } from "vitest";
import { act, fireEvent, render, screen, waitFor, within } from "../../../test-utils/render";
import userEvent from "@testing-library/user-event";
import { useLocation, useNavigate } from "react-router-dom";
import type { GraphSpec } from "../../../components/provisa-graph/model";
import type { HubGraph } from "../../../api/entityInstances";
import type { ColumnPlace, EntityRecord } from "../../../api/entityRecord";
import { useDetailParam } from "../../../components/list/useDetailParam";

vi.mock("../../../context/AuthContext", () => ({
  useAuth: () => ({
    capabilities: ["glossary_read", "create_relationship", "view_governance", "table_registration"],
  }),
}));

const api = vi.hoisted(() => ({ fetchEntityRecord: vi.fn(), fetchRecordCounts: vi.fn() }));
vi.mock("../../../api/entityRecord", () => api);
const hubApi = vi.hoisted(() => ({
  fetchHubGraph: vi.fn(),
  findHubRows: vi.fn(),
  fetchHubRow: vi.fn(),
  fetchNeighbours: vi.fn(),
}));
vi.mock("../../../api/entityInstances", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../../../api/entityInstances")>()),
  ...hubApi,
}));
const golden = vi.hoisted(() => ({ adoptGoldenRecords: vi.fn(), fetchGoldenTags: vi.fn() }));
vi.mock("../../../api/entities", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../../../api/entities")>()),
  ...golden,
}));

// The canvas is drawn by cytoscape, which jsdom has none of: what each graph is given, by its name.
interface Drawn {
  graph: GraphSpec;
  testId: string;
  hint?: string;
  opensOn?: string | null;
  onNodeClick: (id: string, data: (key: string) => unknown) => void;
}
const canvas = vi.hoisted(() => ({ drawn: {} as Record<string, unknown> }));
vi.mock("../../../components/provisa-graph/ProvisaGraph", () => ({
  ProvisaGraph: (props: Drawn) => {
    canvas.drawn[props.testId] = props;
    return <div data-testid={props.testId} />;
  },
}));
const lineage = () => canvas.drawn["entity-record-lineage-graph"] as Drawn;
const related = () => canvas.drawn["entity-instances-graph"] as Drawn;

import { RecordsTab } from "../RecordsTab";

const place = (domain_id: string, table_id: number, table_name: string, column_name: string) =>
  ({
    domain_id,
    table_id,
    table_name,
    column_name,
    alias: null,
    column_alias: null,
  }) satisfies ColumnPlace;
const USER_NAME = place("sales", 1, "users", "name");
const USER_ID = place("sales", 1, "users", "id");
const CONTACT_NAME = place("crm", 2, "contacts", "cname");

const VIEW = {
  table_id: 9,
  domain_id: "sales",
  table_name: "golden_customer",
  made_by: "ann",
  made_at: null,
  refresh_interval: 900,
  kept: [],
  kept_hidden: 0,
  columns: [{ name: "display_name", lineage: "sales.golden_customer.display_name" }],
};

const BOB: EntityRecord = {
  mentions: [],
  text_type: null,
  entity: "customer",
  hub_key: "k1",
  display_name: "Bob Martinez",
  details: {
    norm_name: "bob martinez",
    first_seen: "2026-12-01",
    last_seen: "2026-12-20",
    retired: false,
    excluded: false,
  },
  golden: {
    values: [
      {
        role: "name",
        label: null,
        column: "display_name",
        value: "Bob Martinez",
        reason: "canonical",
        sources: [USER_NAME],
      },
      ...["bobby", "robert"].map((value) => ({
        role: "alias" as const,
        label: null,
        column: "aliases",
        value,
        reason: null,
        sources: [CONTACT_NAME],
      })),
      {
        role: "attribute",
        label: "city",
        column: "city",
        value: "Austin",
        reason: "survivorship:most_recent",
        sources: [place("sales", 1, "users", "city")],
      },
    ],
    name_withheld: false,
    views: [VIEW],
    hidden_count: 0,
    request_domains: [],
    domains: [],
  },
  spellings: [
    { ...USER_NAME, value: "Bob Martinez", rows: 1, equals: 0 },
    { ...CONTACT_NAME, value: "Bobby", rows: 1, equals: 0 },
    { ...USER_ID, value: "7", rows: 1, equals: 1 },
  ],
  sources: [
    {
      ...CONTACT_NAME,
      row: "r2",
      source_id: "salesforce",
      key: [{ ...place("crm", 2, "contacts", "code"), value: "C-1" }],
      values: [{ ...CONTACT_NAME, value: "Bobby", role: "name", key_space: null }],
      evidence: {
        rule: "alias",
        values: [1],
        key_space: null,
        score: 0.9,
        alias: { alias: "Bobby", canonical: "bob martinez", stewards: true, sources: [] },
        reference: null,
      },
    },
    {
      ...USER_NAME,
      row: "r1",
      source_id: "pg",
      key: [{ ...USER_ID, value: "7" }],
      values: [
        { ...USER_ID, value: "7", role: "key", key_space: null },
        { ...USER_NAME, value: "Bob Martinez", role: "name", key_space: null },
      ],
      evidence: {
        rule: "key",
        values: [2],
        key_space: "users",
        score: 1,
        alias: null,
        reference: null,
      },
    },
  ],
};

const hub = (entity: string) => ({
  entity,
  domains: ["*"],
  label: entity,
  key: "hub_key",
  name: "display_name",
  properties: ["hub_key", "display_name"],
});
const GRAPH: HubGraph = {
  hubs: [hub("customer"), hub("company")],
  edges: [
    { type: "WORKS_AT", from: "customer", to: "company", properties: [] },
    { type: "CHILD_OF", from: "company", to: "company", properties: [] },
  ],
};
const ACME = { entity: "company", key: "c1", name: "Acme" };

/** The tab as the Entities page holds it: the record open is the address's. */
function Page() {
  const detail = useDetailParam("entities");
  const { pathname, search } = useLocation();
  const navigate = useNavigate();
  const record = new URLSearchParams(search).get("record");
  return (
    <>
      <output data-testid="address">{`${pathname}${search}`}</output>
      <button data-testid="back" onClick={() => navigate(-1)} />
      <RecordsTab
        key={`${detail.id}|${record}`}
        entity={detail.id as string}
        record={record}
        onRecord={(key) => detail.setParam("record", key)}
      />
    </>
  );
}
const at = (query: string) =>
  render(<Page />, { initialEntries: [`/context/entities?entity=${query}`] });
const opened = async (record: EntityRecord = BOB) => {
  api.fetchEntityRecord.mockResolvedValue(record);
  at("customer&record=k1");
  await screen.findByTestId("entity-record");
};

const cellsOf = (line: HTMLElement) =>
  within(line)
    .getAllByRole("cell")
    .map((c) => c.textContent);
const headsOf = (table: string) =>
  within(screen.getByTestId(table))
    .getAllByRole("columnheader")
    .map((h) => h.textContent);
const linesOf = (table: string) =>
  within(screen.getByTestId(table)).getAllByRole("row").slice(1).map(cellsOf);

const toPage = (pager: string, n: number) =>
  fireEvent.click(within(screen.getByTestId(pager)).getByRole("button", { name: String(n) }));

beforeEach(() => {
  vi.clearAllMocks();
  localStorage.clear();
  canvas.drawn = {};
  api.fetchEntityRecord.mockResolvedValue(BOB);
  api.fetchRecordCounts.mockResolvedValue({
    built: true,
    records: 1200,
    source_rows: 3400,
    review: 2,
  });
  hubApi.fetchHubGraph.mockResolvedValue(GRAPH);
  hubApi.findHubRows.mockResolvedValue({
    rows: [{ entity: "customer", key: "k1", name: "Bob Martinez" }],
    more: false,
  });
  hubApi.fetchNeighbours.mockImplementation(async (_g, row) => ({
    neighbours: row.key === "k1" ? [{ row: ACME, edges: 1 }] : [],
    more: false,
  }));
});

describe("the Records tab before a search", () => {
  it("says how many records, source rows and aliases to review there are", async () => {
    at("customer");
    const counts = await screen.findByTestId("entity-records-counts");
    expect(counts).toHaveTextContent("1,200");
    expect(counts).toHaveTextContent("3,400");
    const review = screen.getByTestId("entity-records-review");
    expect(review).toHaveTextContent("2");
    expect(review).toHaveAttribute("href", "/context/entities?tab=aliases");
  });

  it("counts nothing to review for a reader who decides none", async () => {
    api.fetchRecordCounts.mockResolvedValue({
      built: true,
      records: 1,
      source_rows: 1,
      review: null,
    });
    at("customer");
    await screen.findByTestId("entity-records-counts");
    expect(screen.queryByTestId("entity-records-review")).toBeNull();
  });

  it("says an entity never built has no records yet", async () => {
    api.fetchRecordCounts.mockResolvedValue({
      built: false,
      records: 0,
      source_rows: 0,
      review: null,
    });
    at("customer");
    expect(await screen.findByTestId("entity-records-not-built")).toBeInTheDocument();
  });

  it("opens the record chosen at its own address, and Back returns to the search", async () => {
    at("customer");
    await userEvent.type(await screen.findByTestId("entity-records-find"), "Bob");
    await waitFor(() => expect(hubApi.findHubRows).toHaveBeenLastCalledWith("customer", "Bob"));
    await userEvent.click(
      await screen.findByRole("option", { name: "Bob Martinez", hidden: true }),
    );
    expect(await screen.findByTestId("entity-record")).toBeInTheDocument();
    expect(screen.getByTestId("address")).toHaveTextContent(
      "/context/entities?entity=customer&record=k1",
    );
    expect(screen.getByTestId("entity-records-find")).toHaveValue("Bob Martinez");
    await userEvent.click(screen.getByTestId("back"));
    expect(await screen.findByTestId("entity-records-counts")).toBeInTheDocument();
    expect(screen.queryByTestId("entity-record")).toBeNull();
  });

  it("says why a record the address names cannot be shown", async () => {
    api.fetchEntityRecord.mockRejectedValue(new Error("no such record"));
    at("customer&record=k9");
    expect(await screen.findByTestId("entity-record-problem")).toHaveTextContent("no such record");
  });
});

describe("the golden record", () => {
  it("labels each kept value with its source column and the rule that kept it", async () => {
    await opened();
    expect(headsOf("entity-record-golden-table")).toEqual([
      "Attribute",
      "Value",
      "Source",
      "Why kept",
    ]);
    expect(cellsOf(screen.getByTestId("entity-record-golden-display_name"))).toEqual([
      "Name",
      "Bob Martinez",
      "sales.users.name",
      "From the canonical source",
    ]);
    const city = screen.getByTestId("entity-record-golden-city");
    expect(cellsOf(city)).toEqual(["city", "Austin", "sales.users.city", "The value dated last"]);
    expect(within(city).getByRole("link", { name: "sales.users.city" })).toHaveAttribute(
      "href",
      "/tables?table=1&section=columns&column=city",
    );
    expect(screen.getByTestId("entity-record-adopted")).toHaveTextContent("sales.golden_customer");
    expect(screen.queryByTestId("entity-record-not-adopted")).toBeNull();
  });

  it("has a line for each of 12 attributes, every number as the source gives it", async () => {
    const numbers = ["190.50", "0042", "1200000", "3.0"];
    const values = Array.from({ length: 12 }, (_, i) => ({
      role: "attribute" as const,
      label: `attribute ${i}`,
      column: `a${i}`,
      value: numbers[i] ?? `value ${i}`,
      reason: "survivorship:most_recent",
      sources: [place("sales", 1, "users", `a${i}`)],
    }));
    await opened({ ...BOB, golden: { ...BOB.golden, values } });
    expect(linesOf("entity-record-golden-table")).toEqual(
      values.map((v, i) => [v.label, v.value, `sales.users.a${i}`, "The value dated last"]),
    );
  });

  it("names an attribute of 3 values once, with a line for each", async () => {
    const [, alias] = BOB.golden.values;
    const values = ["bobby", "robert", "rob"].map((value) => ({ ...alias, value }));
    await opened({ ...BOB, golden: { ...BOB.golden, values } });
    expect(linesOf("entity-record-golden-table")).toEqual([
      ["Other names", "bobby", "crm.contacts.cname", "—"],
      ["", "robert", "crm.contacts.cname", "—"],
      ["", "rob", "crm.contacts.cname", "—"],
    ]);
  });

  it("draws 50 of 1,000 kept values, naming the attribute a page opens inside", async () => {
    const [name, alias] = BOB.golden.values;
    const aliases = Array.from({ length: 999 }, (_, i) => ({ ...alias, value: `alias ${i}` }));
    await opened({ ...BOB, golden: { ...BOB.golden, values: [name, ...aliases] } });
    expect(linesOf("entity-record-golden-table")).toHaveLength(50);
    toPage("entity-record-golden-pager", 2);
    const lines = linesOf("entity-record-golden-table");
    expect(lines).toHaveLength(50);
    expect(lines[0].slice(0, 2)).toEqual(["Other names", "alias 49"]);
    expect(lines[1].slice(0, 2)).toEqual(["", "alias 50"]);
  });

  it("cuts no value, however long", async () => {
    const value = "a value of many words ".repeat(20).trim();
    const [name] = BOB.golden.values;
    await opened({ ...BOB, golden: { ...BOB.golden, values: [{ ...name, value }] } });
    const line = screen.getByTestId("entity-record-golden-display_name");
    expect(line).toHaveTextContent(value);
    // The list's own cut of a cell of plain text.
    expect(line.querySelector(".list-cell")).toBeNull();
  });

  it("says no domain has adopted it, offers adoption, and shows it adopted", async () => {
    await opened({ ...BOB, golden: { ...BOB.golden, views: [], domains: ["sales"] } });
    expect(screen.getByTestId("entity-record-not-adopted")).toBeInTheDocument();
    golden.adoptGoldenRecords.mockResolvedValue({});
    golden.fetchGoldenTags.mockResolvedValue({ tags: [] });
    api.fetchEntityRecord.mockResolvedValue(BOB);
    await userEvent.click(screen.getByTestId("entity-golden-adopt"));
    expect(await screen.findByTestId("golden-name")).toHaveValue("golden_customer");
    await userEvent.click(screen.getByTestId("golden-save"));
    expect(await screen.findByTestId("entity-record-adopted")).toBeInTheDocument();
    expect(golden.adoptGoldenRecords).toHaveBeenCalledWith("customer", {
      domain_id: "sales",
      table_name: "golden_customer",
      refresh_interval: 300,
      declined_tags: [],
    });
  });

  it("says a name is withheld apart from a record that has none", async () => {
    const unnamed = { ...BOB, display_name: null };
    await opened({ ...unnamed, golden: { ...BOB.golden, name_withheld: true } });
    expect(screen.getByTestId("entity-record-unnamed")).toHaveTextContent(
      "a source you cannot read",
    );
  });
});

// REQ-2281 (amended 2026-12-27, ONE KIND OF ENTITY)
describe("the mentions of a record in text", () => {
  const NOTE = { ...place("crm", 5, "visits", "note"), text: "Bob M. called", score: 0.91234 };

  it("lists each with its table, column, text and score, and links to the type's handling", async () => {
    await opened({ ...BOB, sources: [], text_type: "person", mentions: [NOTE] });
    expect(linesOf("entity-record-mentions-table")).toEqual([
      ["crm.visits", "note", "Bob M. called", "0.912"],
    ]);
    expect(screen.getByTestId("entity-record-text-handling")).toHaveAttribute(
      "href",
      "/context/entities?tab=settings",
    );
    // Its names were found in text alone: it has no source record.
    expect(screen.queryByTestId("entity-record-sources")).toBeNull();
    expect(screen.queryByTestId("entity-record-lineage")).toBeNull();
  });

  it("says a reader can read no text naming it", async () => {
    await opened({ ...BOB, sources: [], text_type: "person" });
    expect(screen.getByTestId("entity-record-mentions")).toHaveTextContent(
      "No text you can read names this record.",
    );
  });

  it("is not drawn for a record no text names", async () => {
    await opened();
    expect(screen.queryByTestId("entity-record-mentions")).toBeNull();
    expect(screen.getByTestId("entity-record-sources")).toBeInTheDocument();
  });
});

describe("the source records", () => {
  it("lists each with its system, table, key and what matched it", async () => {
    await opened();
    const contact = screen.getByTestId("entity-record-source-r2");
    expect(contact).toHaveTextContent("salesforce");
    expect(contact).toHaveTextContent("crm.contacts");
    expect(within(contact).getByTestId("entity-record-source-key")).toHaveTextContent("code C-1");
    expect(contact).toHaveTextContent("Alias match, score 0.9");
    // REQ-2375: the value it was matched by, and where the record's other rows hold its equal.
    expect(within(contact).getByTestId("entity-record-evidence")).toHaveTextContent(
      "“Bobby” in crm.contacts.cnamematches “Bob Martinez” in sales.users.name",
    );
    expect(within(contact).getByTestId("entity-record-alias")).toHaveTextContent(
      "“Bobby” is a steward's alias of “bob martinez”",
    );
    const user = screen.getByTestId("entity-record-source-r1");
    expect(user).toHaveTextContent("Authoritative key users, score 1");
    expect(within(user).queryByTestId("entity-record-alias")).toBeNull();
  });

  it("is a table of 4 lines, each opening to its record's own values", async () => {
    const [contact, user] = BOB.sources;
    const sources = [contact, user, { ...contact, row: "r3" }, { ...user, row: "r4" }];
    await opened({ ...BOB, sources });
    expect(headsOf("entity-record-sources-table")).toEqual([
      "System",
      "Table",
      "Key",
      "Matched by",
    ]);
    expect(linesOf("entity-record-sources-table")).toHaveLength(4);
    expect(cellsOf(screen.getByTestId("entity-record-source-r1"))).toEqual([
      "pg",
      "sales.users",
      "id 7",
      "Authoritative key users, score 1“7” in sales.users.id",
    ]);
    expect(screen.queryByTestId("entity-record-source-values-r1")).toBeNull();
    // The line opens it, and so does its chevron, which says what it opens.
    const line = screen.getByTestId("entity-record-source-r1");
    await userEvent.click(within(line).getByTestId("entity-record-source-key"));
    expect(screen.getByTestId("entity-record-source-values-r1")).toHaveTextContent("Bob Martinez");
    expect(screen.queryByTestId("entity-record-source-values-r2")).toBeNull();
    const toggle = screen.getByTestId("entity-record-source-toggle-r1");
    expect(toggle).toHaveAttribute("aria-expanded", "true");
    expect(toggle).toHaveAccessibleName("Values of sales.users, id 7");
    await userEvent.click(toggle);
    expect(screen.queryByTestId("entity-record-source-values-r1")).toBeNull();
  });

  it.each([
    ["identifier", "email", "Identifier email, score 1"],
    ["identity_relationship", "contacts.user_ref", "Identity relationship contacts.user_ref"],
    ["name", null, "Name match, score 1"],
    ["surrogate", null, "Surrogate key, score 1"],
  ] as const)("names the rule %s", async (rule, key_space, said) => {
    const [contact] = BOB.sources;
    const evidence = { rule, key_space, score: 1, values: [], alias: null, reference: null };
    await opened({ ...BOB, sources: [{ ...contact, evidence }] });
    expect(screen.getByTestId("entity-record-source-match")).toHaveTextContent(said);
    expect(screen.queryByTestId("entity-record-evidence")).toBeNull();
  });

  it("tells a value's equals in 5 places and counts the rest", async () => {
    const [contact] = BOB.sources;
    const held = Array.from({ length: 12 }, (_, i) => ({ ...USER_NAME, value: `Bob ${i}` }));
    const spellings = [{ ...CONTACT_NAME, value: "Bobby" }, ...held].map((s) => ({
      ...s,
      rows: 1,
      equals: 0,
    }));
    await opened({
      ...BOB,
      spellings,
      sources: [{ ...contact, evidence: { ...contact.evidence, values: [0] } }],
    });
    const told = screen.getByTestId("entity-record-evidence");
    expect(told).toHaveTextContent("matches “Bob 4” in sales.users.name");
    expect(told).not.toHaveTextContent("Bob 5");
    expect(told).toHaveTextContent("and 7 more");
  });

  it.each([
    [
      "the row's own spelling, held by another row too",
      2,
      0,
      "“Bobby” in crm.contacts.cnamematches",
    ],
    ["nothing for a spelling the row alone holds", 1, 0, null],
    ["nothing for a value read masked", 2, null, null],
  ] as const)("tells as a value's equals %s", async (_what, rows, equals, said) => {
    const [contact] = BOB.sources;
    await opened({
      ...BOB,
      spellings: [{ ...CONTACT_NAME, value: "Bobby", rows, equals }],
      sources: [{ ...contact, evidence: { ...contact.evidence, values: [0] } }],
    });
    const told = screen.getByTestId("entity-record-evidence");
    expect(told).toHaveTextContent("“Bobby” in crm.contacts.cname");
    if (said === null) expect(told).not.toHaveTextContent("matches");
    else expect(told).toHaveTextContent(said);
  });

  it("draws 50 of 1,000", async () => {
    const [contact] = BOB.sources;
    const sources = Array.from({ length: 1000 }, (_, i) => ({ ...contact, row: `s${i}` }));
    await opened({ ...BOB, sources });
    expect(linesOf("entity-record-sources-table")).toHaveLength(50);
    toPage("entity-record-sources-pager", 2);
    expect(linesOf("entity-record-sources-table")).toHaveLength(50);
    expect(screen.getByTestId("entity-record-source-s50")).toBeInTheDocument();
    expect(screen.queryByTestId("entity-record-source-s49")).toBeNull();
  });

  it("draws no pager where the lines fit one page", async () => {
    const [contact] = BOB.sources;
    const sources = Array.from({ length: 50 }, (_, i) => ({ ...contact, row: `s${i}` }));
    await opened({ ...BOB, sources });
    expect(linesOf("entity-record-sources-table")).toHaveLength(50);
    expect(screen.queryByTestId("entity-record-sources-pager")).toBeNull();
    expect(screen.queryByTestId("entity-record-golden-pager")).toBeNull();
  });

  it("is open from the start where there is only one", async () => {
    await opened({ ...BOB, sources: [BOB.sources[1]] });
    expect(screen.getByTestId("entity-record-source-values-r1")).toHaveTextContent("Bob Martinez");
  });

  it("names the MDM crosswalk row, and says a key the reader is not served", async () => {
    const [contact] = BOB.sources;
    const reference = {
      ...place("mdm", 5, "xref", "gid"),
      master_id: "G9",
      keys: '["007"]',
    };
    await opened({
      ...BOB,
      sources: [
        {
          ...contact,
          key: null,
          evidence: { ...contact.evidence, rule: "identity_relationship", alias: null, reference },
        },
      ],
    });
    expect(screen.getByTestId("entity-record-reference")).toHaveTextContent(
      'Master id G9, keys ["007"] in mdm.xref',
    );
    expect(screen.getByTestId("entity-record-source-key")).toHaveTextContent(
      "Key not available to you",
    );
  });
});

describe("the lineage", () => {
  it("runs from each source row, by its match, through the hub to each golden column", async () => {
    await opened();
    const { graph } = lineage();
    expect(graph.edges.map((e) => [e.source, e.label, e.target])).toEqual([
      ["row|r2", "Alias match, score 0.9", "hub"],
      ["row|r1", "Authoritative key users, score 1", "hub"],
      ["hub", undefined, "column|sales.golden_customer.display_name"],
    ]);
    expect(graph.groups?.map((g) => g.label)).toEqual(["sales.golden_customer"]);
  });

  it("links each golden column to its column lineage, in the graph and under it", async () => {
    await opened();
    const href = "/lineage?focus=sales.golden_customer.display_name";
    const links = screen.getByTestId("entity-record-lineage-9");
    expect(within(links).getByRole("link", { name: "display_name" })).toHaveAttribute("href", href);
    const column = lineage().graph.nodes.find((n) => n.name === "display_name")!;
    act(() => lineage().onNodeClick(column.id, (k) => column.data?.[k]));
    expect(screen.getByTestId("address")).toHaveTextContent(href);
  });
});

describe("the related records", () => {
  it("draws the records it is connected to, each with its own record view", async () => {
    await opened();
    await waitFor(() =>
      expect(related().graph.nodes.map((n) => n.name)).toEqual(["Bob Martinez", "Acme"]),
    );
    expect(related().hint).toBe("Double-click a record to expand or collapse it");
    // A graph larger than its canvas opens with the record it is about in view.
    expect(related().opensOn).toBe(related().graph.nodes[0].id);
    act(() => related().onNodeClick("company|c1", () => undefined));
    expect(await screen.findByTestId("entity-instance-open")).toHaveAttribute(
      "href",
      "/context/entities?entity=company&record=c1",
    );
  });

  it("has no hint to expand where nothing drawn can be expanded", async () => {
    hubApi.fetchHubGraph.mockResolvedValue({
      ...GRAPH,
      edges: [{ ...GRAPH.edges[1], from: "customer", to: "customer" }],
    });
    hubApi.fetchNeighbours.mockResolvedValue({
      neighbours: [{ row: ACME, edges: 1 }],
      more: false,
    });
    await opened();
    await waitFor(() => expect(related().graph.nodes).toHaveLength(2));
    expect(related().hint).toBeUndefined();
  });

  it("says by name that the entity has no relationships, with where to add one", async () => {
    hubApi.fetchHubGraph.mockResolvedValue({ ...GRAPH, edges: [] });
    await opened();
    expect(await screen.findByTestId("entity-instances-none")).toHaveTextContent(
      "customer has no relationships to other entities.",
    );
    expect(screen.getByTestId("entity-instances-add")).toHaveAttribute("href", "/relationships");
    expect(screen.getByTestId("entity-instance-on-map")).toBeInTheDocument();
  });

  it("says a record with no connection has none", async () => {
    hubApi.fetchNeighbours.mockResolvedValue({ neighbours: [], more: false });
    await opened();
    expect(
      await screen.findByText("Bob Martinez is not connected to any other record."),
    ).toBeVisible();
    expect(screen.queryByTestId("entity-instances-add")).toBeNull();
    expect(screen.queryByTestId("entity-instances-graph")).toBeNull();
  });
});

describe("the hub row's own fields", () => {
  it("are under Details, closed until asked for", async () => {
    await opened();
    expect(screen.queryByTestId("entity-record-details")).toBeNull();
    await userEvent.click(screen.getByTestId("entity-record-details-toggle"));
    const details = await screen.findByTestId("entity-record-details");
    expect(details).toHaveTextContent("k1");
    expect(details).toHaveTextContent("bob martinez");
    expect(details).toHaveTextContent("2026-12-20");
  });
});
