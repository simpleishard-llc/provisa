// Copyright (c) 2026 Kenneth Stott
// Canary: 0c566776-308b-490a-9b46-888528a276e6
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-062, SEE IT IN: each root field of the query opens on the gRPC, JSON:API and OpenAPI pages
// as the same read, run at once. The query is compiled with the variables beside it.

import React from "react";
import { beforeEach, describe, it, expect, vi } from "vitest";
import { render, screen, fireEvent, waitFor, within } from "../../test-utils/render";

const navigate = vi.fn();
vi.mock("react-router-dom", async (importOriginal) => ({
  ...(await importOriginal<typeof import("react-router-dom")>()),
  useNavigate: () => navigate,
}));

// REQ-2469: a person whose rights open the pages the links lead to.
vi.mock("../../context/AuthContext", () => ({
  useAuth: () => ({ capabilities: ["query_development"] }),
}));

const editor = vi.hoisted(() => ({ variables: "" }));
const QUERY = "query Q($n: Int) { orders(limit: $n) { id } customers { id } }";
vi.mock("@graphiql/react", async (importOriginal) => ({
  ...(await importOriginal<typeof import("@graphiql/react")>()),
  useOperationsEditorState: vi.fn(() => [QUERY, vi.fn()]),
  useVariablesEditorState: vi.fn(() => [editor.variables, vi.fn()]),
}));

const REST = "GET /data/rest/sales/orders?fields=id&limit=5";
const JSONAPI = "/data/jsonapi/sales/orders?fields[orders]=id&page[size]=5";
const BODY = { read_mask: { paths: ["id"] }, limit: 5 };
const served = (query: unknown) => ({ query, clause: null, reason: null });

const root = (field: string, apis: unknown) => ({
  sql: `SELECT id FROM ${field}`,
  semantic_sql: `SELECT id FROM ${field}`,
  params: [],
  route: "direct",
  sources: [],
  root_field: field,
  canonical_field: field,
  column_aliases: [],
  compiled_cypher: null,
  cypher_error: null,
  apis,
});

const compileQuery = vi.hoisted(() => vi.fn());
vi.mock("../../hooks/useAdminQueries", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../../hooks/useAdminQueries")>()),
  useCompileQuery: () => ({ compileQuery, loading: false }),
}));

import { provisaToolsPlugin } from "../provisa-tools";

describe("Provisa panel, See it in", () => {
  beforeEach(() => {
    editor.variables = '{ "n": 5 }';
    navigate.mockClear();
    compileQuery.mockReset();
    compileQuery.mockResolvedValue({
      queries: [
        root("orders", {
          grpc: served({ root_field: "orders", variant: "", body: BODY }),
          jsonapi: { ...served(JSONAPI), first_page: null },
          rest: served(REST),
        }),
        root("customers", {
          grpc: { query: null, clause: "limit: 0", reason: "these APIs read at least one row" },
          jsonapi: {
            ...served("/data/jsonapi/sales/customers?page[size]=1000"),
            first_page: { rows: 1000, limit: null, linked: true },
          },
          rest: served("GET /data/rest/sales/customers"),
        }),
      ],
    });
  });

  async function panels() {
    const Content = provisaToolsPlugin("analyst").content as () => React.ReactElement;
    render(<Content />);
    return screen.findAllByTestId("provisa-tools-see-it-in", {}, { timeout: 3000 });
  }

  it("opens a root field's read on each page and runs it", async () => {
    const [orders] = await panels();
    for (const [surface, name, to, state] of [
      ["grpc", "gRPC", "/grpc", { grpcMethod: "QueryOrders()", grpcBody: BODY, autoRun: true }],
      ["jsonapi", "JSON:API", "/jsonapi", { jsonapiUrl: JSONAPI, autoRun: true }],
      ["rest", "OpenAPI", "/openapi", { openApiUrl: REST, autoRun: true }],
    ] as const) {
      const link = within(orders).getByTestId(`see-it-in-query-${surface}`);
      expect(link).toHaveTextContent(`See it in ${name}`);
      fireEvent.click(link);
      expect(navigate).toHaveBeenLastCalledWith(to, { state });
    }
  });

  it("says what an API has no request for, and that a request reads a first page", async () => {
    const [, customers] = await panels();
    expect(within(customers).queryByTestId("see-it-in-query-grpc")).toBeNull();
    const none = within(customers).getByTestId("see-it-in-none-grpc");
    expect(none).toHaveTextContent("limit: 0");
    expect(none).toHaveTextContent("these APIs read at least one row");
    expect(customers).toHaveTextContent("first 1,000 rows");
  });

  it("compiles the query with its variables", async () => {
    await panels();
    await waitFor(() => expect(compileQuery).toHaveBeenCalled());
    const [role, query, variables] = compileQuery.mock.calls[0];
    expect([role, query, variables]).toEqual(["analyst", QUERY, { n: 5 }]);
  });

  it("offers no request while the variables are not JSON yet", async () => {
    editor.variables = '{ "n": ';
    const Content = provisaToolsPlugin("analyst").content as () => React.ReactElement;
    render(<Content />);
    await new Promise((settled) => setTimeout(settled, 900)); // past the panel's 600 ms wait
    expect(compileQuery).not.toHaveBeenCalled();
    expect(screen.queryByTestId("provisa-tools-see-it-in")).toBeNull();
  });
});
