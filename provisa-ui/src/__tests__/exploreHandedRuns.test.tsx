// Copyright (c) 2026 Kenneth Stott
// Canary: ef48ea9b-3324-4912-b2a7-a051003697c2
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2376 (amended 2026-12-23): a query handed to an Explore page to run runs once, with its
// domains in the selection already: a statement's wildcards reach only the selection, and a method
// or table of a domain not selected is not on its page until then.

import type { ReactNode } from "react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { act, screen, waitFor } from "@testing-library/react";
import { useNavigate } from "react-router-dom";
import { render } from "../test-utils/render";

const ROLE = vi.hoisted(() => ({ id: "org_admin", capabilities: [], domain_access: ["*"] }));
vi.mock("../context/AuthContext", () => ({
  useAuth: () => ({ role: ROLE, selectedRoles: [ROLE], actingRoles: "org_admin", loading: false }),
}));
vi.mock("../api/admin", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../api/admin")>()),
  fetchSettings: () => Promise.resolve({ naming: { use_domains: true } }),
}));
const TABLES = vi.hoisted(() => [
  { id: 1, domainId: "sales", tableName: "orders", columns: [{ columnName: "id" }] },
  {
    id: 2,
    domainId: "ontology",
    tableName: "terms",
    columns: [{ columnName: "id" }, { columnName: "name" }],
  },
]);
vi.mock("../hooks/useAdminQueries", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../hooks/useAdminQueries")>()),
  useDomains: () => ({ domains: [], loading: false }),
  useTables: () => ({ tables: TABLES, loading: false, refetch: vi.fn() }),
  useRelationships: () => ({ relationships: [], loading: false, refetch: vi.fn() }),
  useAllRelationships: () => ({ relationships: [], loading: false, refetch: vi.fn() }),
  useUpsertRelationship: () => ({ upsertRelationship: vi.fn() }),
}));
vi.mock("../components/graph/GraphFrame", () => ({ GraphFrame: () => null }));
vi.mock("../components/graph/GraphSidebar", () => ({ Sidebar: () => null }));
vi.mock("../components/graph/Neo4jExportModal", () => ({ Neo4jExportModal: () => null }));

import { DomainFilterProvider } from "../context/DomainFilterContext";
import { GraphPage } from "../pages/GraphPage";
import { GrpcPage } from "../pages/GrpcPage";
import { JsonApiPage } from "../pages/JsonApiPage";

// CodeMirror measures text with Range.getClientRects, which jsdom does not implement.
Range.prototype.getClientRects = () => [] as unknown as DOMRectList;
Range.prototype.getBoundingClientRect = () => new DOMRect();

const label = (domain: string, domainId: string, table: string, id: number) => ({
  label: `${domain}:${table}`,
  domain_label: domain,
  domain_id: domainId,
  table_label: table,
  table_id: id,
  properties: ["id"],
  pk_columns: ["id"],
});
const MODEL = {
  node_labels: [label("Sales", "sales", "Orders", 1), label("Ontology", "ontology", "Terms", 2)],
  relationship_types: [],
  root_fields: [
    { domain_id: "sales", table_name: "orders", graphql_field: "orders" },
    { domain_id: "ontology", table_name: "terms", graphql_field: "terms" },
  ],
  commands: [],
};
const VOCABULARY = {
  prefixes: {},
  classes: [
    {
      iri: "https://p/vocab/ontology/Terms",
      kind: "table",
      labels: ["Ontology:Terms"],
      parameterized: false,
      parameterized_labels: [],
      superclasses: [],
    },
  ],
  predicates: [],
  edges: [],
  concepts: [],
};
/** The proto of the domains asked for: a method of another domain is not in it. */
const proto = (types: string[]) =>
  `syntax = "proto3";\nservice ProvisaService {\n${types
    .map((t) => `  rpc Query${t}(${t}Request) returns (stream ${t});`)
    .join("\n")}\n}\n${types
    .map((t) => `message ${t}Request { int32 limit = 1; }\nmessage ${t} { int32 id = 1; }`)
    .join("\n")}\n`;

/** Every run request the page made, and whether the vocabulary may be read. */
let runs: URL[];
let vocabularyStatus: number;

beforeEach(() => {
  localStorage.clear();
  runs = [];
  vocabularyStatus = 200;
  vi.stubGlobal(
    "fetch",
    vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = new URL(String(input), "http://ui");
      const answer = (body: unknown, status = 200) =>
        new Response(JSON.stringify(body), {
          status,
          headers: { "content-type": "application/json" },
        });
      const path = url.pathname;
      // ops stays out of the selection throughout: with every domain in it, nothing is narrowed.
      if (path === "/data/domains") return answer(["sales", "ontology", "ops"]);
      if (path === "/data/graph-schema") return answer(MODEL);
      if (path === "/data/sparql/vocabulary")
        return answer(vocabularyStatus === 200 ? VOCABULARY : { detail: "no" }, vocabularyStatus);
      if (path.startsWith("/data/proto/"))
        return new Response(
          proto(url.searchParams.get("domains") === "sales" ? ["Orders"] : ["Orders", "Terms"]),
        );
      if ((path === "/data/cypher" || path === "/data/sparql") && init?.method === "POST")
        runs.push(url);
      if (path.startsWith("/data/grpc/")) runs.push(url);
      if (path.startsWith("/data/jsonapi/")) runs.push(url);
      if (path.startsWith("/data/cypher")) return answer({ results: [], labels: [], types: [] });
      if (path.startsWith("/data/jsonapi/")) return answer({ data: [] });
      return answer([]);
    }),
  );
});
afterEach(() => vi.unstubAllGlobals());

function Hand({ to, state }: { to: string; state: unknown }) {
  const navigate = useNavigate();
  return <button onClick={() => navigate(to, { state })}>hand over</button>;
}

/** The page open with sales selected (the system domains start out of the selection), handed
 * ``state``; answers its run requests once nothing more is sent. */
async function handOver(to: string, page: ReactNode, state: unknown): Promise<URL[]> {
  render(
    <DomainFilterProvider>
      <Hand to={to} state={state} />
      {page}
    </DomainFilterProvider>,
    { initialEntries: [to] },
  );
  await act(async () => screen.getByText("hand over").click());
  await waitFor(() => expect(runs.length).toBeGreaterThan(0));
  await act(async () => new Promise((r) => setTimeout(r, 200)));
  return runs;
}

const SPARQL = "SELECT * { ?t a <https://p/vocab/ontology/Terms> ; ?p ?o }";

describe("a query handed over to run", () => {
  it.each([
    ["/graph", <GraphPage key="c" />, { query: "MATCH (t:Terms)--(n) RETURN t, n" }],
    ["/sparql", <GraphPage key="s" language="sparql" />, { query: SPARQL }],
  ])("%s runs it once, under the selection with its domain", async (to, page, state) => {
    const sent = await handOver(to, page, state);
    expect(sent).toHaveLength(1);
    expect(sent[0].searchParams.getAll("domains").sort()).toEqual(["ontology", "sales"]);
  });

  it("/sparql runs it as it stands when its vocabulary cannot be read", async () => {
    vocabularyStatus = 503;
    const sent = await handOver("/sparql", <GraphPage language="sparql" />, { query: SPARQL });
    expect(sent).toHaveLength(1);
  });

  it("/grpc runs the handed method, which the first proto did not have", async () => {
    const sent = await handOver("/grpc", <GrpcPage />, {
      grpcMethod: "QueryTerms()",
      autoRun: true,
    });
    expect(sent.map((u) => u.pathname)).toEqual(["/data/grpc/Terms"]);
  });

  it("/jsonapi runs the handed URL whole, though its table was not listed", async () => {
    const sent = await handOver("/jsonapi", <JsonApiPage />, {
      jsonapiUrl: "/data/jsonapi/ontology/terms?fields[terms]=name&filter[id]=3&sort=-name",
      autoRun: true,
    });
    expect(sent).toHaveLength(1);
    expect(sent[0].pathname).toBe("/data/jsonapi/ontology/terms");
    expect(sent[0].searchParams.get("fields[terms]")).toBe("name");
    expect(sent[0].searchParams.get("filter[id]")).toBe("3");
    expect(sent[0].searchParams.get("sort")).toBe("-name");
  });
});
