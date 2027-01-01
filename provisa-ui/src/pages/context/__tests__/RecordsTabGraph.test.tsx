// Copyright (c) 2026 Kenneth Stott
// Canary: d81958c1-b9b5-4eb2-b067-2e40fc2eb19a
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2459: Find a record stays on the Entities page: an entity's Records tab searches its records
// and opens the record view in its place. REQ-2281 (amended 2026-12-03, INSTANCE GRAPH): from there
// one hub row's own graph: its neighbours one hop out drawn, a neighbour expanded and collapsed, a
// line's edges listed with their attributes, and the row's entity shown on the ERD.

import { beforeEach, describe, expect, it, vi } from "vitest";
import { useState } from "react";
import { useLocation } from "react-router-dom";
import { act, render, screen, waitFor, within } from "../../../test-utils/render";
import userEvent from "@testing-library/user-event";
import type { GraphSpec } from "../../../components/provisa-graph/model";
import type { Branch, HubGraph, HubRow } from "../../../api/entityInstances";

vi.mock("../../../context/AuthContext", () => ({
  useAuth: () => ({ capabilities: ["glossary_read"] }),
}));

const api = vi.hoisted(() => ({
  fetchHubGraph: vi.fn(),
  findHubRows: vi.fn(),
  fetchHubRow: vi.fn(),
  fetchNeighbours: vi.fn(),
  fetchEdges: vi.fn(),
}));
vi.mock("../../../api/entityInstances", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../../../api/entityInstances")>()),
  ...api,
}));

const recordApi = vi.hoisted(() => ({
  fetchEntityRecord: vi.fn(),
  fetchRecordCounts: async () => ({ built: true, records: 2, source_rows: 2, review: null }),
}));
vi.mock("../../../api/entityRecord", () => recordApi);

// The canvas is drawn by cytoscape, which jsdom has none of: what it is given, and its clicks.
interface Drawn {
  graph: GraphSpec;
  selected: string | null;
  onNodeClick: (id: string) => void;
  onEdgeClick: (id: string) => void;
  onDoubleClick: (id: string) => void;
  onMore: (id: string, data: (key: string) => unknown) => void;
  testId: string;
}
const canvas = vi.hoisted(() => ({ props: null as unknown }));
vi.mock("../../../components/provisa-graph/ProvisaGraph", () => ({
  ProvisaGraph: (props: Drawn) => {
    // The record view's lineage is drawn by the same component: RecordView.test's.
    if (props.testId === "entity-instances-graph") canvas.props = props;
    return <div data-testid={props.testId} />;
  },
}));
const drawn = () => canvas.props as Drawn;
const nodes = () => (canvas.props === null ? [] : drawn().graph.nodes.map((n) => n.name));
const lines = () => drawn().graph.edges.map((e) => `${e.source} ${e.label ?? "..."} ${e.target}`);

import { entityErdHref } from "../../../components/graph3d/nodeHref";
import { RecordsTab } from "../RecordsTab";

const hub = (entity: string, domains: string[]) => ({
  entity,
  domains,
  label: entity,
  key: "hub_key",
  name: "display_name",
  properties: ["hub_key", "display_name"],
});
const GRAPH: HubGraph = {
  hubs: [hub("customer", ["crm"]), hub("company", ["sales"])],
  edges: [
    { type: "WORKS_AT", from: "customer", to: "company", properties: ["score"] },
    { type: "CHILD_OF", from: "company", to: "company", properties: ["score"] },
  ],
};
const BOB: HubRow = { entity: "customer", key: "k1", name: "Bob" };
const ACME: HubRow = { entity: "company", key: "c1", name: "Acme" };
const PARENT: HubRow = { entity: "company", key: "c2", name: "Acme Group" };

/** The record view of a row, none of whose parts but its related records are asked about here. */
const recordOf = async (entity: string, key: string) => ({
  entity,
  hub_key: key,
  display_name: key === "c1" ? "Acme" : "Bob",
  details: { norm_name: null, first_seen: null, last_seen: null, retired: false, excluded: false },
  golden: {
    values: [],
    name_withheld: false,
    views: [],
    hidden_count: 0,
    request_domains: [],
    domains: [],
  },
  sources: [],
  mentions: [],
  text_type: null,
});

/** Who works at Acme, and whose child it is. */
async function neighbours(_g: HubGraph, row: HubRow, { edge, way }: Branch, skip: number) {
  const none = { neighbours: [], more: false };
  if (row.key === "k1") return { neighbours: [{ row: ACME, edges: 2 }], more: false };
  if (row.key !== "c1") return none;
  if (edge.type === "CHILD_OF")
    return way === "out" ? { neighbours: [{ row: PARENT, edges: 1 }], more: false } : none;
  if (skip === 0) return { neighbours: [{ row: BOB, edges: 2 }], more: true };
  return {
    neighbours: [{ row: { entity: "customer", key: "k2", name: null }, edges: 1 }],
    more: false,
  };
}

const finds = (rows: HubRow[], more = false) => api.findHubRows.mockResolvedValue({ rows, more });

/** The customer's Records tab, on the record named; what follows a link is at its address. */
function Tab({ opensOn }: { opensOn: string | null }) {
  const [record, setRecord] = useState(opensOn);
  const { pathname, search } = useLocation();
  return (
    <>
      <output data-testid="address">{pathname + search}</output>
      <RecordsTab entity="customer" record={record} onRecord={setRecord} />
    </>
  );
}
const at = (record: string | null) =>
  render(<Tab opensOn={record} />, { initialEntries: ["/context/entities?entity=customer"] });

beforeEach(() => {
  vi.clearAllMocks();
  localStorage.clear();
  canvas.props = null;
  api.fetchHubGraph.mockResolvedValue(GRAPH);
  recordApi.fetchEntityRecord.mockImplementation(recordOf);
  finds([BOB]);
  api.fetchHubRow.mockResolvedValue({ hub_key: "k1", display_name: "Bob", norm_name: null });
  api.fetchNeighbours.mockImplementation(neighbours);
  api.fetchEdges.mockResolvedValue({
    edges: [
      {
        values: { score: 0.9 },
        relationship: { id: "worked-at", alias: "WORKED_AT" },
        attributes: [{ "jobs.salary": 120, "jobs.ended": null }],
      },
    ],
    more: false,
  });
});

describe("finding a record", () => {
  it("finds a record of the entity and opens its record view in the search's place", async () => {
    at(null);
    expect(await screen.findByTestId("entity-records-counts")).toBeInTheDocument();
    await userEvent.type(screen.getByTestId("entity-records-find"), "bo");
    await waitFor(() => expect(api.findHubRows).toHaveBeenLastCalledWith("customer", "bo"));
    await userEvent.click(await screen.findByRole("option", { name: "Bob", hidden: true }));
    expect(await screen.findByTestId("entity-record")).toBeInTheDocument();
    expect(await screen.findByTestId("entity-instances")).toBeInTheDocument();
    expect(screen.queryByTestId("entity-records-counts")).toBeNull();
    await waitFor(() => expect(nodes()).toEqual(["Bob", "Acme"]));
  });

  it("tells two records of one name apart by their keys, and says when more match", async () => {
    finds([BOB, { ...BOB, key: "k7" }], true);
    at(null);
    expect(
      await screen.findByText("More records match: type more of the name."),
    ).toBeInTheDocument();
    await userEvent.click(screen.getByTestId("entity-records-find"));
    expect(
      await screen.findByRole("option", { name: "Bob (k7)", hidden: true }),
    ).toBeInTheDocument();
  });

  it("opens on the record the address names", async () => {
    at("k1");
    await waitFor(() => expect(nodes()).toEqual(["Bob", "Acme"]));
    expect(screen.getByTestId("entity-records-find")).toHaveValue("Bob");
  });

  it("says so when the address names no record the reader may read", async () => {
    recordApi.fetchEntityRecord.mockRejectedValue(new Error("no such record"));
    at("k9");
    expect(await screen.findByTestId("entity-record-problem")).toHaveTextContent("no such record");
    expect(screen.queryByTestId("entity-instances")).toBeNull();
  });

  it("keeps the record and says why when the reader's graph cannot be read", async () => {
    api.fetchHubGraph.mockRejectedValue(new Error("no graph"));
    at("k1");
    expect(await screen.findByText("no graph")).toBeInTheDocument();
    expect(screen.getByTestId("entity-record")).toBeInTheDocument();
    expect(screen.queryByTestId("entity-instances")).toBeNull();
  });
});

describe("a record's graph", () => {
  const opened = async () => {
    at("k1");
    await waitFor(() => expect(nodes()).toEqual(["Bob", "Acme"]));
  };

  it("draws parallel edges as one line with their count", async () => {
    await opened();
    expect(lines()).toEqual(["customer|k1 WORKS_AT ×2 company|c1"]);
  });

  it("expands a neighbour one more hop, reads more of it, and collapses it", async () => {
    await opened();
    act(() => drawn().onDoubleClick("company|c1"));
    await waitFor(() => expect(nodes()).toContain("Acme Group"));
    // Bob is reached from both ends and drawn once, his line once; the rest of Acme's people fold.
    expect(nodes()).toEqual(["Bob", "Acme", "Acme Group", "More WORKS_AT"]);
    expect(lines()).toContain("company|c1 CHILD_OF company|c2");
    const more = drawn().graph.nodes.find((n) => n.kind === "more");
    act(() => drawn().onMore(more!.id, (k) => more!.data![k]));
    // A record no source names is called by its key.
    await waitFor(() => expect(nodes()).toEqual(["Bob", "Acme", "k2", "Acme Group"]));
    expect(api.fetchNeighbours).toHaveBeenLastCalledWith(
      GRAPH,
      ACME,
      { edge: GRAPH.edges[0], way: "in" },
      1,
    );
    act(() => drawn().onDoubleClick("company|c1"));
    await waitFor(() => expect(nodes()).toEqual(["Bob", "Acme"]));
  });

  it("shows the record picked, expands it from its panel, and shows its entity on the ERD", async () => {
    await opened();
    // It opens on the record searched for, whose own fields are the record view's Details.
    expect(screen.queryByTestId("entity-instance-details-toggle")).toBeNull();
    act(() => drawn().onNodeClick("company|c1"));
    const panel = await screen.findByTestId("entity-instance-row");
    // A related record opens its own record view, on that entity's Records tab.
    expect(within(panel).getByRole("link", { name: "Acme" })).toHaveAttribute(
      "href",
      "/context/entities?entity=company&record=c1",
    );
    // Its hub row's fields are read once asked for, one it does not hold left out.
    expect(api.fetchHubRow).not.toHaveBeenCalled();
    await userEvent.click(screen.getByTestId("entity-instance-details-toggle"));
    const facts = await screen.findByTestId("entity-instance-row-facts");
    expect(facts).toHaveTextContent("display_name");
    expect(facts).not.toHaveTextContent("norm_name");
    await userEvent.click(within(panel).getByTestId("entity-instance-toggle"));
    await waitFor(() => expect(nodes()).toContain("Acme Group"));
    await userEvent.click(screen.getByTestId("entity-instance-on-map"));
    expect(screen.getByTestId("address")).toHaveTextContent(entityErdHref("company"));
  });

  it("lists the edges of the line picked with their attributes, a page at a time", async () => {
    api.fetchEdges.mockResolvedValueOnce({
      edges: [{ values: { score: 0.5 }, relationship: null, attributes: [] }],
      more: true,
    });
    await opened();
    act(() => drawn().onEdgeClick(drawn().graph.edges[0].id));
    expect(await screen.findByTestId("entity-instance-edge-facts-0")).toHaveTextContent("0.5");
    await userEvent.click(screen.getByTestId("entity-instance-edge-more"));
    expect(await screen.findByTestId("entity-instance-edge-facts-1")).toHaveTextContent("0.9");
    // Each names the table relationship it comes from, and a junction row's attributes.
    expect(screen.queryByTestId("entity-instance-edge-relationship-0")).toBeNull();
    expect(screen.getByTestId("entity-instance-edge-relationship-1")).toHaveTextContent(
      "WORKED_AT",
    );
    const attributes = screen.getByTestId("entity-instance-edge-attributes-1-0");
    expect(attributes).toHaveTextContent("jobs.salary");
    expect(attributes).toHaveTextContent("120");
    expect(attributes).not.toHaveTextContent("jobs.ended");
    expect(api.fetchEdges).toHaveBeenLastCalledWith(GRAPH, GRAPH.edges[0], "k1", "c1", 1);
    expect(screen.queryByTestId("entity-instance-edge-more")).toBeNull();
  });

  it("says why a hop could not be read, and keeps what is drawn", async () => {
    await opened();
    api.fetchNeighbours.mockRejectedValue(new Error("not yours to read"));
    act(() => drawn().onDoubleClick("company|c1"));
    expect(await screen.findByTestId("entity-instances-error")).toHaveTextContent(
      "not yours to read",
    );
    expect(nodes()).toEqual(["Bob", "Acme"]);
  });
});
