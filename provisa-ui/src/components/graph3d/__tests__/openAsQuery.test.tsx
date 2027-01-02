// Copyright (c) 2026 Kenneth Stott
// Canary: d8f76690-fd86-46fa-95ed-7cfd02dd6178
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2136: a graph view's Open as query (→) opens the view's own query in the surface chosen:
// GraphQL as it runs, SQL, Cypher and SPARQL as it compiles, and the same read on OpenAPI,
// JSON:API, gRPC and OData as the server writes it; none while a focus is set.

import { beforeEach, describe, expect, it, vi } from "vitest";
import { Route, Routes, useLocation } from "react-router-dom";
import { fireEvent, render, screen, waitFor } from "../../../test-utils/render";

vi.mock("../../../context/AuthContext", () => ({ useAuth: () => ({ actingRoles: "analyst" }) }));
const compiles = vi.hoisted(() => ({
  calls: [] as [string, string, boolean | undefined][],
  answer: null as unknown,
}));
vi.mock("../../../hooks/useAdminQueries", () => ({
  useCompileQuery: () => ({
    compileQuery: async (
      role: string,
      query: string,
      _variables?: unknown,
      _flatSql?: boolean,
      _flatCypher?: boolean,
      nodeOnlyCypher?: boolean,
    ) => {
      compiles.calls.push([role, query, nodeOnlyCypher]);
      return compiles.answer;
    },
  }),
}));

const sparqls = vi.hoisted(() => ({ calls: [] as [string, string][] }));
vi.mock("../ontologyCypher", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../ontologyCypher")>()),
  cypherAsSparql: async (role: string, cypher: string) => {
    sparqls.calls.push([role, cypher]);
    return { sparql: `# SPARQL of: ${cypher}`, error: null };
  },
}));

import { OpenAsQuery } from "../OpenAsQuery";
import type { QueryLanguage } from "../useOntology";

const QUERY = "query Ontology {\n  _terms: on_terms { id: id }\n}";

/** Where the control navigated, and what it handed over. */
function Landed() {
  const location = useLocation();
  return <pre data-testid="landed">{JSON.stringify([location.pathname, location.state])}</pre>;
}

function view(query: string | null, focused = false, language: QueryLanguage = "graphql") {
  render(
    <Routes>
      <Route
        path="/"
        element={
          <OpenAsQuery
            query={query}
            language={query === null ? null : language}
            focused={focused}
            testId="x"
          />
        }
      />
      <Route path="*" element={<Landed />} />
    </Routes>,
  );
}

const served = (query: unknown) => ({ query, clause: null, reason: null });
const refused = (clause: string | null, reason: string) => ({ query: null, clause, reason });
const REST = "GET /data/rest/ontology/_terms?fields=id";
const JSONAPI = "/data/jsonapi/ontology/_terms?page[size]=1000";
const ODATA = "/data/odata/on_terms?$select=id&$expand=edgesOut($select=relType)";
const BODY = { read_mask: { paths: ["id"] }, limit: 0 };
/** One root field's requests, as the compile answers them. */
const APIS = {
  rest: served(REST),
  jsonapi: { ...served(JSONAPI), first_page: null },
  grpc: served({ root_field: "on_terms", variant: "", body: BODY }),
  odata: served(ODATA),
};
const API_TARGETS = ["rest", "jsonapi", "grpc", "odata"] as const;

const landed = () => JSON.parse(screen.getByTestId("landed").textContent ?? "null");

beforeEach(() => {
  compiles.calls.length = 0;
  sparqls.calls.length = 0;
  compiles.answer = {
    queries: [
      {
        semantic_sql: 'SELECT "id" FROM "ontology"."_terms"',
        compiled_cypher: "MATCH (n:GlossaryTerm) RETURN n.id",
        cypher_error: null,
        apis: APIS,
      },
    ],
  };
});

/** The compile answers the view's one root with ``apis``. */
function answerApis(apis: unknown) {
  compiles.answer = { queries: [{ root_field: "_terms", semantic_sql: "SELECT 1", apis }] };
}

describe("a graph view's Open as query", () => {
  it("opens the view's query itself in GraphQL", async () => {
    view(QUERY);
    fireEvent.click(screen.getByTestId("x-open-as-query"));
    fireEvent.click(await screen.findByTestId("x-open-as-graphql"));
    expect(landed()).toEqual(["/query", { query: QUERY }]);
  });

  it("opens its compiled semantic SQL in SQL, compiled as the user's role, its Cypher as nodes", async () => {
    view(QUERY);
    fireEvent.click(screen.getByTestId("x-open-as-query"));
    await waitFor(() => expect(screen.getByTestId("x-open-as-sql")).not.toBeDisabled());
    expect(compiles.calls).toEqual([["analyst", QUERY, true]]);
    fireEvent.click(screen.getByTestId("x-open-as-sql"));
    expect(landed()).toEqual([
      "/sql",
      { sql: 'SELECT "id" FROM "ontology"."_terms"', autoRun: true },
    ]);
  });

  it("opens its Cypher in Cypher, and not when it has none", async () => {
    view(QUERY);
    fireEvent.click(screen.getByTestId("x-open-as-query"));
    await waitFor(() => expect(screen.getByTestId("x-open-as-cypher")).not.toBeDisabled());
    fireEvent.click(screen.getByTestId("x-open-as-cypher"));
    expect(landed()).toEqual(["/graph", { query: "MATCH (n:GlossaryTerm) RETURN n.id" }]);
  });

  it("opens each root field as its own Cypher statement, a root with none said in its place", async () => {
    compiles.answer = {
      queries: [
        {
          root_field: "_terms",
          semantic_sql: "SELECT 1",
          apis: APIS,
          compiled_cypher: "MATCH (n:GlossaryTerm) RETURN n.id",
          cypher_error: null,
        },
        {
          root_field: "_term_edges",
          semantic_sql: "SELECT 2",
          apis: APIS,
          compiled_cypher: null,
          cypher_error: "no mapping",
        },
        {
          root_field: "data_products",
          semantic_sql: "SELECT 3",
          apis: APIS,
          compiled_cypher: "MATCH (p:DataProduct) RETURN p.id",
          cypher_error: null,
        },
      ],
    };
    view(QUERY);
    fireEvent.click(screen.getByTestId("x-open-as-query"));
    await waitFor(() => expect(screen.getByTestId("x-open-as-cypher")).not.toBeDisabled());
    fireEvent.click(screen.getByTestId("x-open-as-cypher"));
    expect(landed()).toEqual([
      "/graph",
      {
        query:
          "MATCH (n:GlossaryTerm) RETURN n.id;\n\n// _term_edges: no mapping;\n\n" +
          "MATCH (p:DataProduct) RETURN p.id",
      },
    ]);
  });

  it("offers no Cypher for a query that does not map to it", async () => {
    compiles.answer = {
      queries: [
        { semantic_sql: "SELECT 1", compiled_cypher: null, cypher_error: "no mapping", apis: APIS },
      ],
    };
    view(QUERY);
    fireEvent.click(screen.getByTestId("x-open-as-query"));
    await waitFor(() => expect(screen.getByTestId("x-open-as-sql")).not.toBeDisabled());
    expect(screen.getByTestId("x-open-as-cypher")).toBeDisabled();
  });

  it("opens its one root's SPARQL in SPARQL", async () => {
    compiles.answer = {
      queries: [
        {
          root_field: "glossary_terms",
          semantic_sql: "SELECT 1",
          apis: APIS,
          compiled_cypher: null,
          cypher_error: "no mapping",
          compiled_sparql:
            "PREFIX term: <https://x/vocab/term/>\nSELECT ?t WHERE { ?t a term:Term }",
          sparql_error: null,
        },
      ],
    };
    view(QUERY);
    fireEvent.click(screen.getByTestId("x-open-as-query"));
    await waitFor(() => expect(screen.getByTestId("x-open-as-sparql")).not.toBeDisabled());
    fireEvent.click(screen.getByTestId("x-open-as-sparql"));
    expect(landed()).toEqual([
      "/sparql",
      { query: "PREFIX term: <https://x/vocab/term/>\nSELECT ?t WHERE { ?t a term:Term }" },
    ]);
  });

  it("offers no SPARQL for a root that has none, saying why, nor for several roots", async () => {
    compiles.answer = {
      queries: [
        {
          root_field: "glossary_terms",
          semantic_sql: "SELECT 1",
          apis: APIS,
          compiled_sparql: null,
          sparql_error: "The function sum() has no exact SPARQL form",
        },
      ],
    };
    view(QUERY);
    fireEvent.click(screen.getByTestId("x-open-as-query"));
    await waitFor(() => expect(screen.getByTestId("x-open-as-sql")).not.toBeDisabled());
    expect(screen.getByTestId("x-open-as-sparql")).toBeDisabled();
  });

  it("offers no SPARQL for a query of several roots: each is its own", async () => {
    compiles.answer = {
      queries: [
        {
          root_field: "a",
          semantic_sql: "SELECT 1",
          apis: APIS,
          compiled_sparql: "SELECT ?a WHERE { ?a ?b ?c }",
        },
        {
          root_field: "b",
          semantic_sql: "SELECT 2",
          apis: APIS,
          compiled_sparql: "SELECT ?b WHERE { ?a ?b ?c }",
        },
      ],
    };
    view(QUERY);
    fireEvent.click(screen.getByTestId("x-open-as-query"));
    await waitFor(() => expect(screen.getByTestId("x-open-as-sql")).not.toBeDisabled());
    expect(screen.getByTestId("x-open-as-sparql")).toBeDisabled();
  });

  it.each([
    ["rest", "/openapi", { openApiUrl: REST, autoRun: true }],
    ["jsonapi", "/jsonapi", { jsonapiUrl: JSONAPI, autoRun: true }],
    ["grpc", "/grpc", { grpcMethod: "QueryOn_terms()", grpcBody: BODY, autoRun: true }],
    ["odata", "/odata", { odataUrl: ODATA, autoRun: true }],
  ])("opens the same read on %s, run at once", async (target, route, state) => {
    view(QUERY);
    fireEvent.click(screen.getByTestId("x-open-as-query"));
    await waitFor(() => expect(screen.getByTestId(`x-open-as-${target}`)).not.toBeDisabled());
    fireEvent.click(screen.getByTestId(`x-open-as-${target}`));
    expect(landed()).toEqual([route, state]);
  });

  it("offers no API the read has no request on, naming the part that has none", async () => {
    answerApis({ ...APIS, odata: refused("tables", "OData filters by the row's own columns") });
    view(QUERY);
    fireEvent.click(screen.getByTestId("x-open-as-query"));
    await waitFor(() => expect(screen.getByTestId("x-open-as-rest")).not.toBeDisabled());
    const none = screen.getByTestId("x-open-as-odata");
    expect(none).toBeDisabled();
    fireEvent.mouseEnter(none.parentElement as HTMLElement);
    expect(
      await screen.findByText("tables: OData filters by the row's own columns"),
    ).toBeInTheDocument();
  });

  it("says a JSON:API request reads the first page of more rows", async () => {
    answerApis({
      ...APIS,
      jsonapi: { ...served(JSONAPI), first_page: { rows: 1000, limit: null, linked: true } },
    });
    view(QUERY);
    fireEvent.click(screen.getByTestId("x-open-as-query"));
    await waitFor(() => expect(screen.getByTestId("x-open-as-jsonapi")).not.toBeDisabled());
    fireEvent.mouseEnter(screen.getByTestId("x-open-as-jsonapi").parentElement as HTMLElement);
    expect(await screen.findByText(/first 1,000 rows/)).toBeInTheDocument();
  });

  it("opens each root of a query of several on each API, by its name", async () => {
    const root = (name: string) => ({
      root_field: name,
      semantic_sql: "SELECT 1",
      apis: { ...APIS, rest: served(`GET /data/rest/ontology/${name}`) },
    });
    compiles.answer = { queries: [root("_terms"), root("data_products")] };
    view(QUERY);
    fireEvent.click(screen.getByTestId("x-open-as-query"));
    for (const target of API_TARGETS)
      for (const name of ["_terms", "data_products"])
        expect(await screen.findByTestId(`x-open-as-${target}-${name}`)).toHaveTextContent(name);
    fireEvent.click(screen.getByTestId("x-open-as-rest-data_products"));
    expect(landed()).toEqual([
      "/openapi",
      { openApiUrl: "GET /data/rest/ontology/data_products", autoRun: true },
    ]);
  });

  it("opens nothing while a focus is set, and compiles nothing", async () => {
    view(QUERY, true);
    fireEvent.click(screen.getByTestId("x-open-as-query"));
    for (const target of ["graphql", "sql", "cypher", "sparql", ...API_TARGETS])
      expect(await screen.findByTestId(`x-open-as-${target}`)).toBeDisabled();
    expect(compiles.calls).toEqual([]);
  });

  it("is off before the view has read its query", () => {
    view(null);
    expect(screen.getByTestId("x-open-as-query")).toBeDisabled();
  });
});

describe("All hops' Open as query (REQ-2174, amended 2026-11-26)", () => {
  const CYPHER =
    "MATCH (t:Ontology:Terms {id: 7})-[:KIND_OF|PART_OF*0..4]-(a:Ontology:Terms) " +
    "OPTIONAL MATCH (a)-[r:KIND_OF|PART_OF]->(b:Ontology:Terms) RETURN DISTINCT a, r, b";

  it("opens its Cypher as itself and as its SPARQL, compiling nothing, and offers no GraphQL, SQL or API", async () => {
    view(CYPHER, false, "cypher");
    fireEvent.click(screen.getByTestId("x-open-as-query"));
    for (const other of ["graphql", "sql", ...API_TARGETS])
      expect(await screen.findByTestId(`x-open-as-${other}`)).toHaveAttribute("data-disabled");
    await waitFor(() => expect(screen.getByTestId("x-open-as-sparql")).not.toBeDisabled());
    expect(compiles.calls).toEqual([]);
    expect(sparqls.calls).toEqual([["analyst", CYPHER]]);
    fireEvent.click(screen.getByTestId("x-open-as-cypher"));
    expect(landed()).toEqual(["/graph", { query: CYPHER }]);
  });
});
