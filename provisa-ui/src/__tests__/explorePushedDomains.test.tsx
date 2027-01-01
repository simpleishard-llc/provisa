// Copyright (c) 2026 Kenneth Stott
// Canary: 03bac8df-7a4c-4f5d-9f83-667b9b38341c
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2376 (amended 2026-12-23): each Explore page brings the domains a query handed to it names
// into the navbar's selection. The GraphQL page's is QueryPagePushedDomains.test.tsx, OData's
// ODataPageDomainsPolly.test.tsx, and what bringing one in does useQueryDomains.test.tsx.

import type { ReactNode } from "react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { act, screen, waitFor } from "@testing-library/react";
import { useNavigate } from "react-router-dom";
import { render } from "../test-utils/render";

const ROLE = vi.hoisted(() => ({ id: "org_admin", capabilities: [] }));
vi.mock("../api/favorites", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../api/favorites")>()),
  fetchFavorites: vi.fn(async () => ({ favorites: [] })),
}));
vi.mock("../context/AuthContext", () => ({
  useAuth: () => ({
    role: ROLE,
    selectedRoles: [ROLE],
    actingRoles: "org_admin",
    loading: false,
  }),
}));
const filter = vi.hoisted(() => ({
  checkedDomains: new Set(["sales"]),
  domains: ["sales", "ontology", "ops"],
  domainsEnabled: true,
  domainsPending: false,
  bringDomains: vi.fn((_ids: string[]) => () => undefined),
}));
vi.mock("../context/DomainFilterContext", () => ({ useDomainFilter: () => filter }));
vi.mock("../hooks/useCapability", () => ({ useCapability: () => true }));
const TABLES = vi.hoisted(() => [
  { id: 1, domainId: "sales", tableName: "orders", columns: [{ columnName: "id" }] },
  { id: 2, domainId: "ops", tableName: "shipments", columns: [{ columnName: "id" }] },
]);
const RELATIONSHIPS = vi.hoisted(() => [
  { id: "r1", sourceTableId: 1, targetTableId: 2, physicalName: "shipments" },
]);
vi.mock("../hooks/useAdminQueries", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../hooks/useAdminQueries")>()),
  useRoles: () => ({ roles: [ROLE], loading: false }),
  useDomains: () => ({ domains: [], loading: false }),
  useTables: () => ({ tables: TABLES, loading: false, refetch: vi.fn() }),
  useRelationships: () => ({ relationships: [], loading: false, refetch: vi.fn() }),
  useAllRelationships: () => ({ relationships: RELATIONSHIPS, loading: false, refetch: vi.fn() }),
  useMetrics: () => ({ metrics: [], loading: false }),
  useRegisterTable: () => ({ registerTable: vi.fn() }),
  useUpdateTable: () => ({ updateTable: vi.fn() }),
  useUpsertRelationship: () => ({ upsertRelationship: vi.fn() }),
}));
vi.mock("../components/graph/GraphFrame", () => ({ GraphFrame: () => null }));
vi.mock("../components/graph/GraphSidebar", () => ({ Sidebar: () => null }));
vi.mock("../components/graph/Neo4jExportModal", () => ({ Neo4jExportModal: () => null }));

import { GraphPage } from "../pages/GraphPage";
import { GrpcPage } from "../pages/GrpcPage";
import { JsonApiPage } from "../pages/JsonApiPage";
import { OpenApiPage } from "../pages/OpenApiPage";
import { SqlPage } from "../pages/SqlPage";

// CodeMirror measures text with Range.getClientRects, which jsdom does not implement.
Range.prototype.getClientRects = () => [] as unknown as DOMRectList;
Range.prototype.getBoundingClientRect = () => new DOMRect();

const MODEL = {
  node_labels: [
    {
      label: "Sales:Orders",
      domain_label: "Sales",
      domain_id: "sales",
      table_label: "Orders",
      table_id: 1,
      properties: ["id"],
      pk_columns: ["id"],
    },
    {
      label: "Ontology:Terms",
      domain_label: "Ontology",
      domain_id: "ontology",
      table_label: "Terms",
      table_id: 2,
      properties: ["id"],
      pk_columns: ["id"],
    },
  ],
  relationship_types: [],
  root_fields: [
    { domain_id: "sales", table_name: "orders", graphql_field: "orders" },
    { domain_id: "ontology", table_name: "_terms", graphql_field: "on_terms" },
  ],
  commands: [
    {
      command: "reindex",
      domain_id: "ops",
      graphql_root: "Mutation",
      graphql_field: "reindex",
      names: { grpc: "Reindex" },
    },
  ],
};

const VOCABULARY = {
  prefixes: {},
  classes: [
    ["Orders", "Sales:Orders"],
    ["Terms", "Ontology:Terms"],
  ].map(([name, of]) => ({
    iri: `https://p/${name}`,
    kind: "table",
    labels: [of],
    parameterized: false,
    parameterized_labels: [],
    superclasses: [],
  })),
  predicates: [],
  edges: [],
  concepts: [],
};

beforeEach(() => {
  localStorage.clear();
  filter.bringDomains.mockClear();
  vi.stubGlobal(
    "fetch",
    vi.fn(async (input: RequestInfo | URL) => {
      const url = String(input);
      const answer = (body: unknown) =>
        new Response(JSON.stringify(body), {
          status: 200,
          headers: { "content-type": "application/json" },
        });
      if (url.includes("/query/nl/mode")) return answer({ choices: ["api", "sql_cypher"] });
      if (url === "/data/graph-schema") return answer(MODEL);
      if (url === "/data/sparql/vocabulary") return answer(VOCABULARY);
      if (url.startsWith("/data/cypher")) return answer({ results: [], labels: [], types: [] });
      if (url.startsWith("/data/proto/")) return new Response('syntax = "proto3";');
      return answer([]);
    }),
  );
});
afterEach(() => vi.unstubAllGlobals());

function Hand({ to, state }: { to: string; state: unknown }) {
  const navigate = useNavigate();
  return <button onClick={() => navigate(to, { state })}>hand over</button>;
}

/** The page at ``to`` already open, then handed ``state``. */
async function handOver(to: string, page: ReactNode, state: unknown) {
  render(
    <>
      <Hand to={to} state={state} />
      {page}
    </>,
    { initialEntries: [to] },
  );
  await act(async () => screen.getByText("hand over").click());
}

const PAGES: [string, string, ReactNode, (inside: boolean) => unknown, string][] = [
  [
    "SQL",
    "/sql",
    <SqlPage key="sql" />,
    (inside) => ({ sql: `SELECT * FROM ${inside ? "sales.orders" : "ontology._terms"}` }),
    "ontology",
  ],
  [
    "Cypher",
    "/graph",
    <GraphPage key="graph" />,
    (inside) => ({ query: `MATCH (n:${inside ? "Orders" : "Terms"}) RETURN n` }),
    "ontology",
  ],
  [
    "SPARQL",
    "/sparql",
    <GraphPage key="sparql" language="sparql" />,
    (inside) => ({ query: `SELECT * { ?x a <https://p/${inside ? "Orders" : "Terms"}> }` }),
    "ontology",
  ],
  [
    "gRPC",
    "/grpc",
    <GrpcPage key="grpc" />,
    (inside) => ({ grpcMethod: inside ? "QueryOrders()" : "QueryOn_terms()" }),
    "ontology",
  ],
  [
    "JSON:API",
    "/jsonapi",
    <JsonApiPage key="jsonapi" />,
    (inside) => ({ jsonapiUrl: `/data/jsonapi/${inside ? "sales/orders" : "ontology/_terms"}` }),
    "ontology",
  ],
  [
    "OpenAPI",
    "/openapi",
    <OpenApiPage key="openapi" />,
    (inside) => ({ openApiUrl: `GET /data/rest/${inside ? "sales/orders" : "ops/commands/x"}` }),
    "ops",
  ],
];

describe.each(PAGES)("a query handed to the %s page", (_name, to, page, state, domain) => {
  it("brings in the domain it names that is not selected", async () => {
    await handOver(to, page, state(false));
    await waitFor(() => expect(filter.bringDomains).toHaveBeenCalledWith([domain]));
    expect(filter.bringDomains).toHaveBeenCalledTimes(1);
  });

  it("brings in none when what it names is selected", async () => {
    await handOver(to, page, state(true));
    await act(async () => new Promise((r) => setTimeout(r, 50)));
    expect(filter.bringDomains).not.toHaveBeenCalled();
  });
});

describe("the SQL and Cypher editors", () => {
  it.each([
    ["/sql", <SqlPage key="sql" />, { sql: "SELECT * FROM ontology._terms" }, "ontology._terms"],
    ["/graph", <GraphPage key="graph" />, { query: "MATCH (n:Terms) RETURN n" }, "Terms"],
  ])(
    "%s marks a name outside the selection, and says its domain",
    async (to, page, state, name) => {
      // The mocked selection never takes the domain in, so the name stays outside it.
      await handOver(to, page, state);
      expect(await screen.findByTestId("outside-domain-ontology")).toHaveTextContent(name);
      // The graph pages show their query on one line until it is opened to edit.
      const collapsed = document.querySelector<HTMLElement>(".gf-header-query-collapsed");
      if (collapsed) act(() => collapsed.click());
      await waitFor(() =>
        expect(document.querySelector(".outside-domains-mark")).toHaveTextContent(name),
      );
    },
  );
});

it("a JSON:API URL brings in the domain of a table it includes", async () => {
  await handOver("/jsonapi", <JsonApiPage />, {
    jsonapiUrl: "/data/jsonapi/sales/orders?include=shipments.id",
  });
  await waitFor(() => expect(filter.bringDomains).toHaveBeenCalledWith(["ops"]));
});
