// Copyright (c) 2026 Kenneth Stott
// Canary: d5e2f8a1-4b7c-4d9e-8f3a-2c1b6e5a9d7f
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

import { describe, it, expect } from "vitest";
import { buildTableLabel, buildErdElements, erdJson } from "../components/erd/erd-model";
import { erdGraph } from "../components/erd/erd-graph";
import { graphElements } from "../components/provisa-graph/model";
import { graphStylesheet } from "../components/provisa-graph/stylesheet";
import {
  NODE_TYPES,
  SIZE,
  graphTokens,
  typeShape,
  type NodeType,
} from "../components/provisa-graph/tokens";
import type { RegisteredTable, Relationship, Domain, TableColumn } from "../types/admin";

// ── fixtures ──────────────────────────────────────────────────────────────────

function makeCol(overrides: Partial<TableColumn> = {}): TableColumn {
  return {
    id: 1,
    columnName: "col",
    computedSqlAlias: "col",
    computedGqlAlias: "col",
    visibleTo: [],
    masks: [],
    alias: null,
    description: null,
    dataType: null,
    nativeFilterType: null,
    isPrimaryKey: false,
    isForeignKey: false,
    isAlternateKey: false,
    scope: "public",
    isImplicitMeasure: false,
    isImplicitDimension: false,
    ...overrides,
  };
}

function makeTable(overrides: Partial<RegisteredTable> = {}): RegisteredTable {
  return {
    id: 1,
    version: 1,
    sourceId: "src1",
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
    mvRefreshInterval: 0,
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
    productIds: [], // REQ-1634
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

function makeRel(overrides: Partial<Relationship> = {}): Relationship {
  return {
    id: 1,
    sourceTableId: 1,
    targetTableId: 2,
    sourceTableName: "orders",
    sourceDomainId: "sales",
    targetTableName: "customers",
    sourceColumn: "customer_id",
    targetColumn: "id",
    cardinality: "many-to-one",
    materialize: false,
    refreshInterval: 0,
    targetFunctionName: null,
    functionArg: null,
    alias: null,
    graphqlAlias: null,
    physicalName: null,
    computedCypherAlias: null,
    autoSuggested: false,
    disableCypher: false,
    sameEntity: false,
    relationKind: "identity",
    relationKindConfirmed: false,
    needsReview: false,
    withdrawn: false,
    // REQ-1586: an FK/PK relationship declares no junction.
    viaTableId: null,
    viaTableName: null,
    viaSourceColumn: null,
    viaTargetColumn: null,
    viaTypeColumn: null,
    viaTypeValue: null,
    viaLabelSource: null,
    shape: "direct",
    properties: [],
    parameters: [],
    // The Cypher type the server serves the edge as (REQ-1586); set where a test reads it.
    cypherType: null,
    ...overrides,
  };
}

const DOMAIN_SALES: Domain = {
  id: "sales",
  description: "Sales domain",
  isSystem: false,
  stewards: [],
  stewardField: { people: [], roles: [] },
  effectiveStewards: [],
};
const DOMAIN_HR: Domain = {
  id: "hr",
  description: "HR domain",
  isSystem: false,
  stewards: [],
  stewardField: { people: [], roles: [] },
  effectiveStewards: [],
};
const NO_HIDDEN = new Set<string>();

// ── buildTableLabel ───────────────────────────────────────────────────────────

/** The domain of a table's node or a domain's own; the Tables view draws no entity's box. */
const domainIdOf = ({ data }: ReturnType<typeof buildErdElements>["nodes"][number]) =>
  data.type === "entity" ? undefined : data.domainId;

describe("buildTableLabel", () => {
  const cols = [
    makeCol({ id: 1, columnName: "id", computedSqlAlias: "id", isPrimaryKey: true }),
    makeCol({
      id: 2,
      columnName: "customer_id",
      computedSqlAlias: "customer_id",
      isForeignKey: true,
    }),
    makeCol({ id: 3, columnName: "amount", computedSqlAlias: "amount" }),
  ];

  it("none: returns just the name, lineCount 1", () => {
    const { label, lineCount } = buildTableLabel("orders", cols, "none");
    expect(label).toBe("orders");
    expect(lineCount).toBe(1);
  });

  it("key: returns name + separator + pk + fk cols only", () => {
    const { label, lineCount } = buildTableLabel("orders", cols, "key");
    expect(label).toContain("orders");
    expect(label).toContain("id");
    expect(label).toContain("customer_id");
    expect(label).not.toContain("amount");
    expect(lineCount).toBeGreaterThan(1);
  });

  it("all: returns all columns", () => {
    const { label, lineCount } = buildTableLabel("orders", cols, "all");
    expect(label).toContain("amount");
    expect(lineCount).toBe(cols.length + 2); // name + separator + cols
  });

  it("key with no key columns falls back to name only", () => {
    const noCols = [makeCol({ isPrimaryKey: false, isForeignKey: false })];
    const { label, lineCount } = buildTableLabel("foo", noCols, "key");
    expect(label).toBe("foo");
    expect(lineCount).toBe(1);
  });

  it("all with no columns returns just the name", () => {
    const { label, lineCount } = buildTableLabel("foo", [], "all");
    expect(label).toBe("foo");
    expect(lineCount).toBe(1);
  });

  it("uses alias (computedSqlAlias) in the label", () => {
    const col = makeCol({ columnName: "raw", computedSqlAlias: "nice_name" });
    const { label } = buildTableLabel("t", [col], "all");
    expect(label).toContain("nice_name");
    expect(label).not.toContain("raw");
  });
});

// ── buildErdElements ──────────────────────────────────────────────────────────

describe("buildErdElements", () => {
  const t1 = makeTable({ id: 1, domainId: "sales", tableName: "orders" });
  const t2 = makeTable({ id: 2, domainId: "sales", tableName: "customers" });
  const t3 = makeTable({ id: 3, domainId: "hr", tableName: "employees" });
  // cross-domain relationship: sales.orders → hr.employees
  const crossRel = makeRel({
    id: 2,
    sourceTableId: 1,
    targetTableId: 3,
    sourceDomainId: "sales",
    targetTableName: "employees",
  });
  const intraRel = makeRel({ id: 1, sourceTableId: 1, targetTableId: 2 });

  const tables = [t1, t2, t3];
  const domains = [DOMAIN_SALES, DOMAIN_HR];

  it("creates domain nodes for each used domain", () => {
    const { nodes } = buildErdElements(tables, [intraRel], domains, new Set(), NO_HIDDEN, "none");
    const domainNodes = nodes.filter((n) => n.classes === "erd-domain");
    expect(domainNodes.map((n) => domainIdOf(n))).toEqual(
      expect.arrayContaining(["sales", "hr"]),
    );
  });

  it("creates table nodes as children of domain nodes", () => {
    const { nodes } = buildErdElements(tables, [intraRel], domains, new Set(), NO_HIDDEN, "none");
    const tableNodes = nodes.filter((n) => n.classes === "erd-table");
    expect(tableNodes).toHaveLength(3);
    const ordersNode = tableNodes.find((n) => n.data.type === "table" && n.data.tableId === 1);
    expect(ordersNode?.data.type === "table" && ordersNode.data.parent).toBe("d:sales");
  });

  it("creates edges for visible table pairs", () => {
    const { edges } = buildErdElements(tables, [intraRel], domains, new Set(), NO_HIDDEN, "none");
    expect(edges).toHaveLength(1);
    expect(edges[0].data.source).toBe("t:1");
    expect(edges[0].data.target).toBe("t:2");
    expect(edges[0].data.proxy).toBe(false);
  });

  it("collapsed domain hides its table nodes but keeps domain node", () => {
    const { nodes } = buildErdElements(
      tables,
      [intraRel],
      domains,
      new Set(["sales"]),
      NO_HIDDEN,
      "none",
    );
    const domainNodes = nodes.filter((n) => n.classes === "erd-domain");
    const tableNodes = nodes.filter((n) => n.classes === "erd-table");
    expect(domainNodes.map((n) => domainIdOf(n))).toContain("sales");
    expect(tableNodes.every((n) => domainIdOf(n) !== "sales")).toBe(true);
  });

  it("collapsed source domain produces proxy edge from domain node to target table", () => {
    const { edges } = buildErdElements(
      tables,
      [crossRel],
      domains,
      new Set(["sales"]),
      NO_HIDDEN,
      "none",
    );
    expect(edges).toHaveLength(1);
    expect(edges[0].data.source).toBe("d:sales");
    expect(edges[0].data.target).toBe("t:3");
    expect(edges[0].data.proxy).toBe(true);
  });

  it("collapsed target domain produces proxy edge from source table to domain node", () => {
    const { edges } = buildErdElements(
      tables,
      [crossRel],
      domains,
      new Set(["hr"]),
      NO_HIDDEN,
      "none",
    );
    expect(edges).toHaveLength(1);
    expect(edges[0].data.source).toBe("t:1");
    expect(edges[0].data.target).toBe("d:hr");
    expect(edges[0].data.proxy).toBe(true);
  });

  it("both domains collapsed: proxy edge domain→domain", () => {
    const { edges } = buildErdElements(
      tables,
      [crossRel],
      domains,
      new Set(["sales", "hr"]),
      NO_HIDDEN,
      "none",
    );
    expect(edges).toHaveLength(1);
    expect(edges[0].data.source).toBe("d:sales");
    expect(edges[0].data.target).toBe("d:hr");
    expect(edges[0].data.proxy).toBe(true);
  });

  it("intra-domain collapsed: no edge (same collapsed domain source and target)", () => {
    const { edges } = buildErdElements(
      tables,
      [intraRel],
      domains,
      new Set(["sales"]),
      NO_HIDDEN,
      "none",
    );
    expect(edges).toHaveLength(0);
  });

  it("proxy edges deduplicate when multiple rels collapse to same domain pair", () => {
    const rel2 = makeRel({ id: 3, sourceTableId: 1, targetTableId: 3 });
    const rel3 = makeRel({ id: 4, sourceTableId: 2, targetTableId: 3 });
    const { edges } = buildErdElements(
      tables,
      [crossRel, rel2, rel3],
      domains,
      new Set(["sales", "hr"]),
      NO_HIDDEN,
      "none",
    );
    // All three collapse to d:sales → d:hr; should appear once
    expect(edges).toHaveLength(1);
  });

  it("hidden domain: tables and domain node excluded, no edges to/from it", () => {
    const { nodes, edges } = buildErdElements(
      tables,
      [crossRel],
      domains,
      new Set(),
      new Set(["hr"]),
      "none",
    );
    const domainNodes = nodes.filter((n) => n.classes === "erd-domain");
    const tableNodes = nodes.filter((n) => n.classes === "erd-table");
    expect(domainNodes.every((n) => domainIdOf(n) !== "hr")).toBe(true);
    expect(tableNodes.every((n) => domainIdOf(n) !== "hr")).toBe(true);
    expect(edges).toHaveLength(0);
  });

  it("hiddenDomains filters out unwanted domain's tables", () => {
    // activeDomain was removed in 312e63a3; callers now pass hiddenDomains to scope the view.
    const { nodes } = buildErdElements(tables, [], domains, new Set(), new Set(["sales"]), "none");
    const tableNodes = nodes.filter((n) => n.classes === "erd-table");
    expect(tableNodes).toHaveLength(1);
    expect(tableNodes[0].data.type === "table" && tableNodes[0].data.tableId).toBe(3);
  });

  it("skips edges where targetTableId is null", () => {
    const fnRel = makeRel({ targetTableId: null });
    const { edges } = buildErdElements([t1], [fnRel], domains, new Set(), NO_HIDDEN, "none");
    expect(edges).toHaveLength(0);
  });

  it("domain node carries description from Domain list", () => {
    const { nodes } = buildErdElements(tables, [], domains, new Set(), NO_HIDDEN, "none");
    const salesNode = nodes.find((n) => n.classes === "erd-domain" && domainIdOf(n) === "sales");
    expect(salesNode?.data.description).toBe("Sales domain");
  });

  it("uses table alias when set", () => {
    const aliased = makeTable({ id: 4, domainId: "sales", tableName: "ord", alias: "Orders" });
    const { nodes } = buildErdElements([aliased], [], domains, new Set(), NO_HIDDEN, "none");
    const tableNode = nodes.find(
      (n) => n.classes === "erd-table" && n.data.type === "table" && n.data.tableId === 4,
    );
    expect(tableNode?.data.type === "table" && tableNode.data.tableName).toBe("Orders");
  });
});

// ── junction-backed relationships (REQ-1588) ──────────────────────────────────

describe("buildErdElements — junction relationships", () => {
  const pets = makeTable({ id: 10, domainId: "sales", tableName: "pets" });
  const companions = makeTable({
    id: 11,
    domainId: "sales",
    tableName: "pet_companions",
    columns: [makeCol({ id: 1, columnName: "pet_id", isForeignKey: true })],
  });
  const owners = makeTable({ id: 12, domainId: "sales", tableName: "owners" });
  const domains = [DOMAIN_SALES, DOMAIN_HR];

  function viaRel(overrides: Partial<Relationship> = {}): Relationship {
    return makeRel({
      id: 100,
      sourceTableId: 10,
      targetTableId: 10,
      viaTableId: 11,
      viaTableName: "pet_companions",
      viaSourceColumn: "pet_id",
      viaTargetColumn: "companion_pet_id",
      viaTypeColumn: "relation_type",
      viaTypeValue: "bonded_pair",
      viaLabelSource: "column",
      shape: "junction",
      properties: [],
      cypherType: "BONDED_PAIR",
      cardinality: "many-to-many",
      ...overrides,
    });
  }

  it("draws two legs through the junction node instead of one direct edge", () => {
    const { edges } = buildErdElements(
      [pets, companions, owners],
      [viaRel({ targetTableId: 12 })],
      domains,
      new Set(),
      NO_HIDDEN,
      "none",
    );
    expect(edges).toHaveLength(2);
    const inLeg = edges.find((e) => e.data.target === "t:11");
    const outLeg = edges.find((e) => e.data.source === "t:11");
    expect(inLeg?.data.source).toBe("t:10");
    expect(outLeg?.data.target).toBe("t:12");
    expect(edges.every((e) => e.data.via)).toBe(true);
    expect(edges.every((e) => e.classes.includes("erd-rel--via"))).toBe(true);
  });

  it("both legs carry the type and the cardinality", () => {
    const { edges } = buildErdElements(
      [pets, companions, owners],
      [viaRel({ targetTableId: 12 })],
      domains,
      new Set(),
      NO_HIDDEN,
      "none",
    );
    expect(edges.map((e) => e.data.label)).toEqual(["BONDED_PAIR N:M", "BONDED_PAIR N:M"]);
    const outLeg = edges.find((e) => e.data.source === "t:11");
    expect(outLeg?.data.pathType).toBe("BONDED_PAIR");
  });

  it("one junction node carries a distinct labeled path per relationship", () => {
    const rels = [
      viaRel({ id: 100, viaTypeValue: "bonded_pair" }),
      viaRel({ id: 101, viaTypeValue: "littermate", cypherType: "LITTERMATE" }),
      viaRel({ id: 102, viaTypeValue: "shares_enclosure", cypherType: "SHARES_ENCLOSURE" }),
    ];
    const { nodes, edges } = buildErdElements(
      [pets, companions],
      rels,
      domains,
      new Set(),
      NO_HIDDEN,
      "none",
    );
    expect(nodes.filter((n) => n.classes.includes("erd-junction"))).toHaveLength(1);
    // A self-join's two legs mirror each other, so each path folds into one bidirectional leg.
    expect(edges).toHaveLength(3);
    expect(edges.every((e) => e.data.bidirectional)).toBe(true);
    expect(new Set(edges.map((e) => e.data.pathType))).toEqual(
      new Set(["BONDED_PAIR", "LITTERMATE", "SHARES_ENCLOSURE"]),
    );
    expect(new Set(edges.map((e) => e.data.id)).size).toBe(3);
  });

  it("parallel paths get their own label row so one does not cover the rest", () => {
    const rels = [
      viaRel({ id: 100, viaTypeValue: "bonded_pair" }),
      viaRel({ id: 101, viaTypeValue: "littermate", cypherType: "LITTERMATE" }),
      viaRel({ id: 102, viaTypeValue: "shares_enclosure", cypherType: "SHARES_ENCLOSURE" }),
    ];
    const { edges } = buildErdElements(
      [pets, companions],
      rels,
      domains,
      new Set(),
      NO_HIDDEN,
      "none",
    );
    // The label offsets are derived from pathIndex, so every edge sharing a node pair — in either
    // direction, since both legs are drawn in the same band — needs a distinct one.
    expect(new Set(edges.map((e) => e.data.pathIndex))).toEqual(new Set([0, 1, 2]));
  });

  it("a lone edge keeps the first row", () => {
    const { edges } = buildErdElements(
      [pets, companions],
      [viaRel()],
      domains,
      new Set(),
      NO_HIDDEN,
      "none",
    );
    expect(edges.map((e) => e.data.pathIndex)).toEqual([0]);
  });

  it("the junction node is a diamond showing its name only", () => {
    const { nodes } = buildErdElements(
      [pets, companions],
      [viaRel()],
      domains,
      new Set(),
      NO_HIDDEN,
      "all",
    );
    const jn = nodes.find((n) => n.data.type === "table" && n.data.tableId === 11);
    expect(jn?.classes).toBe("erd-table erd-junction");
    expect(jn?.data.type === "table" && jn.data.junction).toBe(true);
    expect(jn?.data.type === "table" && jn.data.displayLabel).toBe("pet_companions");
    const entity = nodes.find((n) => n.data.type === "table" && n.data.tableId === 10);
    expect(entity?.data.type === "table" && entity.data.junction).toBe(false);
  });

  it("the erd-junction tag draws the junction as the graph's one diamond, its legs plain lines", () => {
    // REQ-2239 (A JUNCTION IS A DIAMOND): the one exception to the single node shape.
    const erd = buildErdElements(
      [pets, owners, companions],
      [viaRel({ targetTableId: 12 })],
      domains,
      new Set(),
      NO_HIDDEN,
      "all",
    );
    const spec = erdGraph(erd, []);
    expect(spec.nodes.find((n) => n.id === "t:11")?.type).toBe("junction");
    expect(spec.nodes.find((n) => n.id === "t:10")?.type).toBe("table");
    const els = graphElements(spec, "all");
    const junction = els.find((e) => e.data.id === "t:11");
    const entity = els.find((e) => e.data.id === "t:10");
    expect(junction?.data.shape).toBe("diamond");
    expect(junction?.data.w).toBe(SIZE.diamondWidth);
    expect(junction?.data.h).toBe(SIZE.diamondHeight);
    // Its name only: no type row, no body (REQ-2239, compact).
    expect(junction?.data.label).toBe("pet_companions");
    expect(entity?.data.shape).toBe("box");
    expect(entity?.data.w).toBe(SIZE.nodeWidth);
    // Its legs are solid, drawn as every edge is: no tone of their own (REQ-2239).
    const legs = spec.edges.filter((e) => e.source === "t:11" || e.target === "t:11");
    expect(legs).toHaveLength(2);
    expect(legs.every((e) => !("tone" in e) && !e.dashed)).toBe(true);
    // The stylesheet draws a diamond for that shape, and for nothing else.
    const sheet = graphStylesheet(graphTokens(false));
    const diamonds = sheet.filter((r) => (r.style as Record<string, unknown>).shape === "diamond");
    expect(diamonds.map((r) => r.selector)).toEqual(['node[kind = "node"][shape = "diamond"]']);
    const shaped = (Object.keys(NODE_TYPES) as NodeType[]).filter(
      (t) => typeShape(t) === "diamond",
    );
    expect(shaped).toEqual(["junction"]);
  });

  it("draws every ERD line in the shared edge colour, keeping its cardinality arrows", () => {
    // REQ-2239 (amended 2026-11-27): ERD edges use the shared edge colour. A direct line and a
    // junction's legs alike carry no colour of their own; only hover, selection and a search
    // match light a line, in every kind of graph.
    const erd = buildErdElements(
      [pets, owners, companions],
      [viaRel({ targetTableId: 12 })],
      domains,
      new Set(),
      NO_HIDDEN,
      "all",
    );
    const spec = erdGraph(erd, []);
    expect(spec.edges.length).toBeGreaterThan(0);
    expect(spec.edges.every((e) => e.arrow === "target" || e.arrow === "both")).toBe(true);
    const els = graphElements(spec, "all").filter((e) => e.group === "edges");
    for (const el of els) expect(Object.keys(el.data)).not.toContain("tone");
    for (const dark of [false, true]) {
      const t = graphTokens(dark);
      const sheet = graphStylesheet(t);
      const coloured = sheet.filter(
        (r) =>
          r.selector.startsWith("edge") && "line-color" in (r.style as Record<string, unknown>),
      );
      const rest = coloured.filter((r) => !/\.(lit|focused|picked|match)\b/.test(r.selector));
      expect(rest.map((r) => r.selector)).toEqual(["edge"]);
      expect((rest[0].style as Record<string, unknown>)["line-color"]).toBe(t.edge);
      expect((rest[0].style as Record<string, unknown>)["target-arrow-color"]).toBe(t.edge);
    }
  });

  it("a hidden junction collapses to a direct A→B edge labeled with the type", () => {
    const hrCompanions = makeTable({ id: 11, domainId: "hr", tableName: "pet_companions" });
    const { edges } = buildErdElements(
      [pets, owners, hrCompanions],
      [viaRel({ targetTableId: 12 })],
      domains,
      new Set(),
      new Set(["hr"]),
      "none",
    );
    expect(edges).toHaveLength(1);
    expect(edges[0].data.source).toBe("t:10");
    expect(edges[0].data.target).toBe("t:12");
    expect(edges[0].data.label).toBe("BONDED_PAIR");
    expect(edges[0].data.via).toBe(false);
  });

  it("a collapsed junction domain does not become a routing hop", () => {
    const hrCompanions = makeTable({ id: 11, domainId: "hr", tableName: "pet_companions" });
    const { edges } = buildErdElements(
      [pets, owners, hrCompanions],
      [viaRel({ targetTableId: 12 })],
      domains,
      new Set(["hr"]),
      NO_HIDDEN,
      "none",
    );
    expect(edges).toHaveLength(1);
    expect(edges[0].data.source).toBe("t:10");
    expect(edges[0].data.target).toBe("t:12");
    expect(edges[0].data.via).toBe(false);
  });

  it("a self-referencing junction relationship still renders", () => {
    // pets → pets through pet_companions: the direct form would be dropped as a self-loop.
    const { edges } = buildErdElements(
      [pets, companions],
      [viaRel()],
      domains,
      new Set(),
      NO_HIDDEN,
      "none",
    );
    // The two legs mirror each other, so they fold into one leg that points both ways.
    expect(edges).toHaveLength(1);
    expect(edges[0].data.bidirectional).toBe(true);
  });
});

describe("buildErdElements — complementary rows", () => {
  const t1 = makeTable({ id: 1, domainId: "sales", tableName: "orders" });
  const t2 = makeTable({ id: 2, domainId: "sales", tableName: "customers" });
  const tables = [t1, t2];
  const domains = [DOMAIN_SALES];
  const fwd = makeRel({ id: 1, sourceTableId: 1, targetTableId: 2, alias: "KNOWS" });
  const back = makeRel({ id: 2, sourceTableId: 2, targetTableId: 1, alias: "KNOWS" });

  it("folds a row and its mirror-image complement into one bidirectional edge", () => {
    const { edges } = buildErdElements(tables, [fwd, back], domains, new Set(), NO_HIDDEN, "none");
    expect(edges).toHaveLength(1);
    expect(edges[0].data.id).toBe("r:1");
    expect(edges[0].data.bidirectional).toBe(true);
  });

  it("keeps two edges when the name differs", () => {
    const other = makeRel({ ...back, alias: "SERVES" });
    const { edges } = buildErdElements(tables, [fwd, other], domains, new Set(), NO_HIDDEN, "none");
    expect(edges).toHaveLength(2);
    expect(edges.every((e) => !e.data.bidirectional)).toBe(true);
  });

  it("keeps two edges when the cardinality differs", () => {
    const other = makeRel({ ...back, cardinality: "one-to-many" });
    const { edges } = buildErdElements(tables, [fwd, other], domains, new Set(), NO_HIDDEN, "none");
    expect(edges).toHaveLength(2);
  });

  it("two one-to-many legs folded together read as many-to-many", () => {
    const pets = makeTable({ id: 10, domainId: "sales", tableName: "pets" });
    const companions = makeTable({
      id: 11,
      domainId: "sales",
      tableName: "pet_companions",
    });
    const rel = makeRel({
      id: 100,
      sourceTableId: 10,
      targetTableId: 10,
      viaTableId: 11,
      viaTableName: "pet_companions",
      viaTypeValue: "bonded_pair",
      viaLabelSource: "column",
      shape: "junction",
      properties: [],
      cypherType: "BONDED_PAIR",
      cardinality: "one-to-many",
    });
    const { edges } = buildErdElements(
      [pets, companions],
      [rel],
      [DOMAIN_SALES],
      new Set(),
      NO_HIDDEN,
      "none",
    );
    expect(edges).toHaveLength(1);
    expect(edges[0].data.label).toBe("BONDED_PAIR N:M");
    expect(edges[0].data.cardinality).toBe("many-to-many");
  });

  it("a third mirror row does not unfold the pair", () => {
    const back2 = makeRel({ ...back, id: 3, sourceColumn: "other_id" });
    const { edges } = buildErdElements(
      tables,
      [fwd, back, back2],
      domains,
      new Set(),
      NO_HIDDEN,
      "none",
    );
    expect(edges.map((e) => e.data.id)).toEqual(["r:1"]);
    expect(edges[0].data.bidirectional).toBe(true);
  });
});

// ── erdJson (REQ-524) ─────────────────────────────────────────────────────────

describe("erdJson", () => {
  const orders = makeTable({
    id: 1,
    domainId: "sales",
    tableName: "orders",
    columns: [
      makeCol({ columnName: "id", dataType: "integer", isPrimaryKey: true }),
      makeCol({ columnName: "customer_id", dataType: "integer", isForeignKey: true }),
    ],
  });
  const customers = makeTable({ id: 2, domainId: "sales", tableName: "customers" });
  const employees = makeTable({ id: 3, domainId: "hr", tableName: "employees" });
  const tables = [orders, customers, employees];
  const domains = [DOMAIN_SALES, DOMAIN_HR];
  const rels = [
    makeRel({ id: 1, sourceTableId: 1, targetTableId: 2 }),
    makeRel({ id: 2, sourceTableId: 1, targetTableId: 3, targetTableName: "employees" }),
  ];

  it("lists the drawn domains, tables with their columns, and relationships by table name", () => {
    const json = erdJson(buildErdElements(tables, rels, domains, new Set(), NO_HIDDEN, "all"));
    expect(json.domains.map((d) => d.id).sort()).toEqual(["hr", "sales"]);
    expect(json.tables.map((t) => t.name).sort()).toEqual(["customers", "employees", "orders"]);
    expect(json.tables.find((t) => t.name === "orders")?.columns).toEqual([
      { name: "id", dataType: "integer", primaryKey: true, foreignKey: false, description: null },
      {
        name: "customer_id",
        dataType: "integer",
        primaryKey: false,
        foreignKey: true,
        description: null,
      },
    ]);
    expect(json.relationships.map((r) => [r.source, r.target, r.cardinality])).toEqual([
      ["orders", "customers", "many-to-one"],
      ["orders", "employees", "many-to-one"],
    ]);
  });

  it("says what is drawn: a collapsed domain stands in for its tables", () => {
    const json = erdJson(
      buildErdElements(tables, rels, domains, new Set(["hr"]), NO_HIDDEN, "none"),
    );
    expect(json.tables.map((t) => t.name)).not.toContain("employees");
    expect(json.relationships.map((r) => r.target)).toContain("domain:hr");
  });

  it("is the same JSON whatever the column detail of the picture", () => {
    const all = erdJson(buildErdElements(tables, rels, domains, new Set(), NO_HIDDEN, "all"));
    const none = erdJson(buildErdElements(tables, rels, domains, new Set(), NO_HIDDEN, "none"));
    expect(none).toEqual(all);
  });
});

// REQ-1921: a withdrawn table (by itself or through its source) and a withdrawn relationship are
// drawn dashed; a table in production keeps its solid border.
describe("buildErdElements — withdrawn tables and relationships", () => {
  const live = makeTable({ id: 1, domainId: "sales", tableName: "orders" });
  const withdrawn = makeTable({ id: 2, domainId: "sales", tableName: "staging", withdrawn: true });
  const viaSource = makeTable({
    id: 3,
    domainId: "sales",
    tableName: "landing",
    sourceWithdrawn: true,
  });
  const rels = [
    makeRel({ id: 1, sourceTableId: 1, targetTableId: 2, withdrawn: true }),
    makeRel({ id: 2, sourceTableId: 3, targetTableId: 1, withdrawn: true }),
    makeRel({ id: 3, sourceTableId: 1, targetTableId: 1 }),
  ];
  const build = () =>
    buildErdElements(
      [live, withdrawn, viaSource],
      rels,
      [DOMAIN_SALES],
      new Set(),
      new Set(),
      "all",
    );

  it("marks a table withdrawn by itself or through its source, and its relationships", () => {
    const erd = build();
    const node = (id: string) => erd.nodes.find((n) => n.data.id === id)?.data;
    expect(node("t:1")).toMatchObject({ withdrawn: false });
    expect(node("t:2")).toMatchObject({ withdrawn: true });
    expect(node("t:3")).toMatchObject({ withdrawn: true });
    expect(erd.edges.find((e) => e.data.relationshipId === "1")?.data.withdrawn).toBe(true);
  });

  it("draws a withdrawn table's border dashed and a withdrawn relationship's line dashed", () => {
    const spec = erdGraph(build(), [live, withdrawn, viaSource]);
    expect(spec.nodes.find((n) => n.id === "t:2")?.withdrawn).toBe(true);
    expect(spec.nodes.find((n) => n.id === "t:1")?.withdrawn).toBeUndefined();
    expect(spec.edges.find((e) => e.data?.relationshipId === "1")?.dashed).toBe(true);
    const els = graphElements(spec, "all");
    expect(els.find((e) => e.data.id === "t:2")?.data.withdrawn).toBe("yes");
    expect(els.find((e) => e.data.id === "t:3")?.data.withdrawn).toBe("yes");
    expect(els.find((e) => e.data.id === "t:1")?.data.withdrawn).toBeUndefined();
    const sheet = graphStylesheet(graphTokens(false));
    const rule = sheet.find((r) => r.selector === 'node[withdrawn = "yes"]');
    expect((rule?.style as Record<string, unknown>)["border-style"]).toBe("dashed");
  });
});
