// Copyright (c) 2026 Kenneth Stott
// Canary: 9b3d5f17-2c84-4e6a-a0f9-7d1e6c4b8a25
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-266, REQ-603: the GraphQL page hands SQL Explorer the statement the role can send itself --
// the compiled statement before governance, with its provisa-params values -- never the governed
// statement, whose _provisa_source relations SQL Explorer's run refuses (V008).

import React from "react";
import { describe, it, expect, vi } from "vitest";
import { render, screen, fireEvent, waitFor } from "../../test-utils/render";

const navigate = vi.fn();
vi.mock("react-router-dom", async (importOriginal) => ({
  ...(await importOriginal<typeof import("react-router-dom")>()),
  useNavigate: () => navigate,
}));

vi.mock("@graphiql/react", async (importOriginal) => ({
  ...(await importOriginal<typeof import("@graphiql/react")>()),
  useOperationsEditorState: vi.fn(() => ["{ orders(limit: 25) { id } }", vi.fn()]),
  useVariablesEditorState: vi.fn(() => ["", vi.fn()]),
}));

const GOVERNED =
  'SELECT "orders"."id" FROM (SELECT "_provisa_source"."id" AS "id" FROM "sales"."orders" ' +
  'AS "_provisa_source") AS "orders" LIMIT $1';
const SENDABLE = '-- provisa-params: $1=25\nSELECT "orders"."id" FROM "sales"."orders" LIMIT $1';

vi.mock("../../hooks/useAdminQueries", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../../hooks/useAdminQueries")>()),
  useCompileQuery: () => ({
    compileQuery: vi.fn().mockResolvedValue({
      queries: [
        {
          sql: GOVERNED,
          semantic_sql: SENDABLE,
          params: [25],
          route: "direct",
          sources: [],
          root_field: "orders",
          canonical_field: "orders",
          column_aliases: [],
          compiled_cypher: null,
          cypher_error: null,
          apis: {
            grpc: { query: null, clause: null, reason: "not under test" },
            jsonapi: { query: null, clause: null, reason: "not under test", first_page: null },
            rest: { query: null, clause: null, reason: "not under test" },
          },
        },
      ],
    }),
    loading: false,
  }),
}));

import { provisaToolsPlugin } from "../provisa-tools";

describe("Provisa panel, Open in SQL", () => {
  it("hands SQL Explorer the sendable statement with its values, not the governed one", async () => {
    const Content = provisaToolsPlugin("analyst").content as () => React.ReactElement;
    render(<Content />);
    const open = await screen.findByLabelText("Open in SQL", {}, { timeout: 3000 });
    fireEvent.click(open);
    await waitFor(() => expect(navigate).toHaveBeenCalled());
    const [path, options] = navigate.mock.calls[0];
    expect(path).toBe("/sql");
    expect(options.state.sql).not.toMatch(/_provisa_/i);
    expect(options.state.sql).toContain("-- provisa-params: $1=25");
    expect(options.state.sql).toContain('"sales"."orders"');
  });
});
