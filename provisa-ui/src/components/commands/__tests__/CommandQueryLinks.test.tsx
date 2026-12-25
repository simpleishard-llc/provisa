// Copyright (c) 2026 Kenneth Stott
// Canary: 9369dcdc-7d19-41c6-949d-c46f294b9824
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-1159 (amended 2026-11-27): a command's detail draws a Query it line, one link per surface the
// command is called on for the acting role: a command excluded from GraphQL (the APOC functions)
// is still called on SQL and Cypher. Choosing a link first asks for the command's arguments, a
// required one refused by name, then opens that surface's Explore tab with the call filled in. A
// command with no arguments opens at once.

import { describe, expect, it, vi } from "vitest";
import userEvent from "@testing-library/user-event";
import type { ReactElement } from "react";
import { Route, Routes, useLocation } from "react-router-dom";
import { render, screen } from "../../../test-utils/render";
import type { ServedCommand, CommandCall } from "../commandQueries";
import { CommandQueryLinks } from "../CommandQueryLinks";

// REQ-2469: a person whose rights open every page the links lead to.
vi.mock("../../../context/AuthContext", () => ({
  useAuth: () => ({ capabilities: ["chat", "query_development"] }),
}));

const TO_FLOAT: ServedCommand = {
  command: "apoc_convert_to_float",
  domain_id: "meta",
  impl_kind: "sql_expression",
  graphql_root: null,
  graphql_field: null,
  names: {
    sql: "apoc_convert_to_float",
    cypher: "apoc.convert.toFloat",
    rest: null,
    mcp: null,
    grpc: null,
  },
};
const LIST_SCHEMAS: ServedCommand = {
  command: "provisa.list_schemas",
  domain_id: "meta",
  impl_kind: "builtin",
  graphql_root: "Query",
  graphql_field: "provisa_list_schemas",
  names: {
    sql: "provisa.list_schemas",
    cypher: "provisa.list_schemas",
    rest: "provisa.list_schemas",
    // Its MCP binding is excluded: the list_schemas tool is its MCP face.
    mcp: "list_schemas",
    grpc: "provisa_list_schemas",
  },
};
const ARCHIVE: ServedCommand = {
  command: "archive_orders",
  domain_id: "sales",
  impl_kind: "python",
  graphql_root: "Mutation",
  graphql_field: "sales__archiveOrders",
  names: {
    sql: "archive_orders",
    cypher: "archive_orders",
    rest: null,
    mcp: "archive_orders",
    grpc: "sales_archive_orders",
  },
};

vi.mock("../../relationships/useRelationshipSurfaces", () => ({
  useRelationshipSurfaces: () => ({
    reader: null,
    graph: { commands: [TO_FLOAT, LIST_SCHEMAS, ARCHIVE] },
    vocabulary: null,
    odata: null,
  }),
}));

/** The page a link opened, and the hand-off it carried. */
function Opened() {
  const location = useLocation();
  return (
    <pre data-testid="opened">
      {JSON.stringify({ to: location.pathname, state: location.state })}
    </pre>
  );
}

function routed(ui: ReactElement) {
  return render(
    <Routes>
      <Route path="/" element={ui} />
      <Route path="*" element={<Opened />} />
    </Routes>,
  );
}

const opened = () => JSON.parse(screen.getByTestId("opened").textContent ?? "null");

const toFloat: CommandCall = {
  name: "apoc_convert_to_float",
  kind: "query",
  arguments: [{ name: "value", type: "json" }],
};
const listSchemas: CommandCall = { name: "provisa.list_schemas", kind: "query", arguments: [] };
const archive: CommandCall = {
  name: "archive_orders",
  kind: "mutation",
  arguments: [
    { name: "before", type: "date" },
    { name: "note", type: "String", default: "none" },
  ],
};

const links = () =>
  [...screen.getByTestId("command-query-links").querySelectorAll("[data-testid]")]
    .map((el) => el.getAttribute("data-testid") ?? "")
    .filter((id) => id.startsWith("command-query-"))
    .map((id) => id.slice("command-query-".length));

describe("a command's Query it line", () => {
  it("links only the surfaces a command excluded from GraphQL is called on", () => {
    routed(<CommandQueryLinks call={toFloat} actingRole="analyst" tables={[]} />);
    expect(links()).toEqual(["cypher", "sql"]);
  });

  it("links MCP where the command's MCP binding names a tool, and no REST without a REST name", () => {
    routed(<CommandQueryLinks call={archive} actingRole="analyst" tables={[]} />);
    expect(links()).toEqual(["cypher", "sql", "grpc", "mcp"]);
  });

  it("asks for the arguments first, and refuses a missing required one by name", async () => {
    routed(<CommandQueryLinks call={toFloat} actingRole="analyst" tables={[]} />);
    await userEvent.click(screen.getByTestId("command-query-sql"));
    expect(screen.getByRole("dialog")).toHaveTextContent("apoc_convert_to_float in SQL");
    expect(screen.queryByTestId("opened")).toBeNull();
    await userEvent.click(screen.getByTestId("command-args-open"));
    expect(screen.getByTestId("form-problem")).toHaveTextContent("value");
    expect(screen.queryByTestId("opened")).toBeNull();
  });

  it("opens SQL with the expression function selected on the value entered", async () => {
    routed(<CommandQueryLinks call={toFloat} actingRole="analyst" tables={[]} />);
    await userEvent.click(screen.getByTestId("command-query-sql"));
    await userEvent.type(screen.getByTestId("command-arg-value"), '"2.5"');
    await userEvent.click(screen.getByTestId("command-args-open"));
    expect(opened()).toEqual({
      to: "/sql",
      state: { sql: "select apoc_convert_to_float('2.5')", autoRun: true },
    });
  });

  it("opens Cypher with the expression function returned on the value entered", async () => {
    routed(<CommandQueryLinks call={toFloat} actingRole="analyst" tables={[]} />);
    await userEvent.click(screen.getByTestId("command-query-cypher"));
    await userEvent.type(screen.getByTestId("command-arg-value"), "7");
    await userEvent.click(screen.getByTestId("command-args-open"));
    expect(opened()).toEqual({
      to: "/graph",
      state: { query: "RETURN apoc.convert.toFloat(7)" },
    });
  });

  it("hands a write to the MCP chat as a draft naming its tool and the values entered", async () => {
    routed(<CommandQueryLinks call={archive} actingRole="analyst" tables={[]} />);
    await userEvent.click(screen.getByTestId("command-query-mcp"));
    expect(screen.getByRole("dialog")).toHaveTextContent("archive_orders in MCP");
    await userEvent.type(screen.getByTestId("command-arg-before"), "2026-01-31");
    await userEvent.click(screen.getByTestId("command-args-open"));
    expect(opened()).toEqual({
      to: "/explore",
      state: {
        mcpDraft:
          "Call the call_command tool with these arguments: " +
          '{"name":"archive_orders","arguments":{"before":"2026-01-31"}}',
      },
    });
  });

  it("opens a command with no arguments at once, without asking", async () => {
    routed(<CommandQueryLinks call={listSchemas} actingRole="analyst" tables={[]} />);
    expect(links()).toEqual(["cypher", "sql", "rest", "grpc", "jsonapi", "mcp"]);
    await userEvent.click(screen.getByTestId("command-query-sql"));
    expect(screen.queryByRole("dialog")).toBeNull();
    expect(opened()).toEqual({
      to: "/sql",
      state: { sql: "select * from provisa.list_schemas()", autoRun: true },
    });
  });

  it("asks the MCP chat to call a system command's tool face at once", async () => {
    routed(<CommandQueryLinks call={listSchemas} actingRole="analyst" tables={[]} />);
    await userEvent.click(screen.getByTestId("command-query-mcp"));
    expect(screen.queryByRole("dialog")).toBeNull();
    expect(opened()).toEqual({
      to: "/explore",
      state: {
        mcpQuestion:
          'Call the call_command tool with these arguments: {"name":"list_schemas","arguments":{}}',
      },
    });
  });

  it("opens gRPC on the command's GraphQL binding, the name CallCommand binds it by", async () => {
    routed(<CommandQueryLinks call={listSchemas} actingRole="analyst" tables={[]} />);
    await userEvent.click(screen.getByTestId("command-query-grpc"));
    expect(opened()).toEqual({
      to: "/grpc",
      state: {
        grpcCommand: "provisa_list_schemas",
        grpcBody: { name: "provisa_list_schemas", args: {} },
        autoRun: true,
      },
    });
  });
});
