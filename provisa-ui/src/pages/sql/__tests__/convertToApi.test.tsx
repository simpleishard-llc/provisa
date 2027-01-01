// Copyright (c) 2026 Kenneth Stott
// Canary: 8e772d68-7237-4399-a1be-07936b17ec37
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2377: the SQL explorer's Convert to API icon button and the answer it opens: each surface's
// equivalent with a link into its explorer, or the clause with none there and why.

import { describe, expect, it, vi, beforeEach } from "vitest";
import { fireEvent, screen, waitFor } from "@testing-library/react";
import { Route, Routes, useLocation } from "react-router-dom";
import { renderWithProviders } from "../../../test-utils/render";
import * as api from "../../../api/admin";
import type { SqlConversion } from "../../../api/admin";
import { convertedLinks, CONVERT_SURFACES } from "../convertLinks";
import { ConvertToApiModal } from "../ConvertToApiModal";
import { SqlEditorPanel } from "../SqlEditorPanel";
import type { SqlTab } from "../types";

// REQ-2425: the editor's pin control is shown to a signed-in person.
vi.mock("../../../context/AuthContext", () => ({
  useAuth: () => ({ capabilities: ["chat", "query_development"], authEnabled: true }),
}));
vi.mock("../../../api/admin", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../../../api/admin")>()),
  convertSql: vi.fn(),
}));
const convertSql = vi.mocked(api.convertSql);

const none = { query: null, clause: "ORDER BY id", reason: "gRPC reads rows in no order" };
const CONVERSION: SqlConversion = {
  graphql: { query: "{ orders(limit: 5) { id } }", clause: null, reason: null, missing: [] },
  rest: { query: "GET /data/rest/sales/orders?fields=id&limit=5", clause: null, reason: null },
  jsonapi: {
    query: "/data/jsonapi/sales/orders?fields[orders]=id&page[size]=5",
    clause: null,
    reason: null,
    first_page: null,
  },
  grpc: none,
  mcp: {
    query: { tool: "run_sql", arguments: { sql: "select id from sales.orders limit 5" } },
    clause: null,
    reason: null,
  },
  cypher: { query: "MATCH (a:Orders)\nRETURN a.id\nLIMIT 5", clause: null, reason: null },
  sparql: { query: null, clause: null, reason: "No IRI base is set." },
};
const ASK = (tool: string, args: string) => `${tool}:${args}`;

describe("convertedLinks", () => {
  it("opens each equivalent in its explorer, run at once", () => {
    const links = convertedLinks(
      {
        ...CONVERSION,
        grpc: {
          query: {
            root_field: "orders",
            variant: "GroupBy",
            body: { by: ["region"], funcs: ["count"] },
          },
          clause: null,
          reason: null,
        },
      },
      ASK,
    );
    expect(links.map((l) => l.surface)).toEqual([...CONVERT_SURFACES]);
    const byName = Object.fromEntries(links.map((l) => [l.surface, l]));
    expect(byName.graphql).toMatchObject({
      link: { to: "/query", state: { query: CONVERSION.graphql.query, autoRun: true } },
    });
    expect(byName.rest).toMatchObject({
      link: { to: "/openapi", state: { openApiUrl: CONVERSION.rest.query, autoRun: true } },
    });
    expect(byName.jsonapi).toMatchObject({
      link: { to: "/jsonapi", state: { jsonapiUrl: CONVERSION.jsonapi.query, autoRun: true } },
    });
    expect(byName.grpc).toMatchObject({
      link: {
        to: "/grpc",
        state: {
          grpcMethod: "QueryOrdersGroupBy()",
          grpcBody: { by: ["region"], funcs: ["count"] },
          autoRun: true,
        },
      },
    });
    expect(byName.mcp).toMatchObject({
      link: {
        to: "/explore",
        state: { mcpQuestion: 'run_sql:{"sql":"select id from sales.orders limit 5"}' },
      },
    });
    // The Graph page runs what it is handed unless it is held: no autoRun.
    expect(byName.cypher).toMatchObject({
      link: { to: "/graph", state: { query: CONVERSION.cypher.query } },
    });
  });

  it("carries the clause with no equivalent and why", () => {
    const byName = Object.fromEntries(convertedLinks(CONVERSION, ASK).map((l) => [l.surface, l]));
    expect(byName.grpc).toEqual({
      surface: "grpc",
      clause: "ORDER BY id",
      reason: "gRPC reads rows in no order",
    });
  });

  it("refuses an answer with neither a query nor a reason", () => {
    expect(() =>
      convertedLinks({ ...CONVERSION, rest: { query: null, clause: null, reason: null } }, ASK),
    ).toThrow(/neither a query nor a reason/);
  });
});

function Where() {
  const location = useLocation();
  return <div data-testid="where">{`${location.pathname} ${JSON.stringify(location.state)}`}</div>;
}

describe("ConvertToApiModal", () => {
  beforeEach(() => {
    convertSql.mockReset();
  });

  it("shows each surface's equivalent and opens it in its explorer", async () => {
    convertSql.mockResolvedValue(CONVERSION);
    renderWithProviders(
      <Routes>
        <Route
          path="/sql"
          element={
            <ConvertToApiModal
              opened
              onClose={() => {}}
              sql="select id from sales.orders limit 5"
              role="analyst"
            />
          }
        />
        <Route path="*" element={<Where />} />
      </Routes>,
      { initialEntries: ["/sql"] },
    );
    expect(convertSql).toHaveBeenCalledWith("select id from sales.orders limit 5", "analyst");
    expect(await screen.findByTestId("sql-convert-query-graphql")).toHaveTextContent(
      "{ orders(limit: 5) { id } }",
    );
    fireEvent.click(screen.getByTestId("sql-convert-tab-grpc"));
    const noneThere = await screen.findByTestId("sql-convert-none-grpc");
    expect(noneThere).toHaveTextContent("ORDER BY id");
    expect(noneThere).toHaveTextContent("gRPC reads rows in no order");
    fireEvent.click(screen.getByTestId("sql-convert-tab-rest"));
    fireEvent.click(await screen.findByTestId("sql-convert-open-rest"));
    expect(await screen.findByTestId("where")).toHaveTextContent(
      "/openapi " + JSON.stringify({ openApiUrl: CONVERSION.rest.query, autoRun: true }),
    );
  });

  it("says a JSON:API request is the first page and how to read the rest", async () => {
    const page = (limit: number | null, linked = true): SqlConversion => ({
      ...CONVERSION,
      jsonapi: { ...CONVERSION.jsonapi, first_page: { rows: 1000, limit, linked } },
    });
    const shown = async (conversion: SqlConversion) => {
      convertSql.mockResolvedValue(conversion);
      const { unmount } = renderWithProviders(
        <ConvertToApiModal opened onClose={() => {}} sql="select 1" role="analyst" />,
      );
      fireEvent.click(await screen.findByTestId("sql-convert-tab-jsonapi"));
      await screen.findByTestId("sql-convert-open-jsonapi");
      const text = screen.queryByTestId("sql-convert-first-page-jsonapi")?.textContent ?? null;
      unmount();
      return text;
    };
    expect(await shown(page(null))).toBe(
      "This request reads the first 1,000 rows. Follow links.next in each answer for the rest.",
    );
    expect(await shown(page(5000))).toBe(
      "This request reads the first 1,000 rows. Follow links.next in each answer for the rest, " +
        "and stop at 5,000 rows, the statement's LIMIT.",
    );
    // A grouped answer has no links.
    expect(await shown(page(null, false))).toBe(
      "This request reads the first 1,000 rows. Raise page[number] by one for each next page.",
    );
    expect(await shown(page(5000, false))).toBe(
      "This request reads the first 1,000 rows. Raise page[number] by one for each next page, " +
        "and stop at 5,000 rows, the statement's LIMIT.",
    );
    expect(await shown(CONVERSION)).toBeNull();
  });

  it("quotes no part of the statement where none is to blame", async () => {
    convertSql.mockResolvedValue(CONVERSION);
    renderWithProviders(
      <ConvertToApiModal opened onClose={() => {}} sql="select 1" role="analyst" />,
    );
    fireEvent.click(await screen.findByTestId("sql-convert-tab-sparql"));
    const none = await screen.findByTestId("sql-convert-none-sparql");
    expect(none).toHaveTextContent("No SPARQL equivalent.");
    expect(none).toHaveTextContent("No IRI base is set.");
    expect(none.querySelector("pre")).toBeNull();
    const clause = screen.getByTestId("sql-convert-none-grpc").querySelector("pre");
    expect(clause).toHaveTextContent("ORDER BY id");
  });

  it("draws the open link in the dialog's action row, for the tab in view only (REQ-1968)", async () => {
    convertSql.mockResolvedValue(CONVERSION);
    renderWithProviders(
      <ConvertToApiModal opened onClose={() => {}} sql="select 1" role="analyst" />,
    );
    const open = await screen.findByTestId("sql-convert-open-graphql");
    const row = open.closest(".form-footer");
    expect(row).not.toBeNull();
    expect(screen.getByTestId("modal-footer-bar")).toContainElement(row as HTMLElement);
    expect(screen.queryByTestId("sql-convert-open-rest")).toBeNull();
    fireEvent.click(screen.getByTestId("sql-convert-tab-grpc"));
    await screen.findByTestId("sql-convert-none-grpc");
    await waitFor(() => expect(screen.queryByTestId("sql-convert-open-graphql")).toBeNull());
    expect(screen.queryByTestId("sql-convert-open-grpc")).toBeNull();
    // With no action the bar is empty, so the dialog draws no button bar at all.
    expect(screen.getByTestId("modal-footer-bar")).toBeEmptyDOMElement();
  });

  it("says why the conversion could not be asked for", async () => {
    convertSql.mockRejectedValue(new Error("the server is down"));
    renderWithProviders(
      <ConvertToApiModal opened onClose={() => {}} sql="select 1" role="analyst" />,
    );
    expect(await screen.findByTestId("sql-convert-error")).toHaveTextContent("the server is down");
  });
});

describe("the Convert to API button", () => {
  beforeEach(() => {
    convertSql.mockReset();
  });

  const noop = () => {};
  const props = {
    tabs: [] as SqlTab[],
    activeTabId: "t1",
    switchTab: noop,
    addTab: noop,
    closeTab: noop,
    renameTab: noop,
    nlText: "",
    setNlText: noop,
    nlLoading: false,
    setNlLoading: noop,
    nlError: "",
    setNlError: noop,
    setSqlText: noop,
    role: "analyst",
    sqlExtensions: [],
    outside: [],
    outsideError: null,
    editorViewRef: { current: null },
    copied: false,
    handleCopy: noop,
    running: false,
    handleRun: noop,
    handleStop: noop,
    handleAnalyze: noop,
    analyzeChoices: null,
    chooseAnalyze: noop,
    dismissAnalyzeChoices: noop,
    analyzing: false,
    sampleMode: "first" as const,
    setSampleMode: noop,
    sampleSize: 100,
    setSampleSize: noop,
    roles: ["analyst"],
    allRoles: null,
    setRole: noop,
    asOf: null,
    setAsOf: noop,
    asRecorded: null,
    setAsRecorded: noop,
    timesOffered: { asOf: true, asRecorded: true },
    boundParams: [],
    viewTable: null,
    viewSaving: false,
    setViewSaving: noop,
    updateTable: async () => ({ success: true, message: "" }),
    onViewSaved: noop,
    canCreateView: false,
    canRequestView: false,
    onOpenViewModal: noop,
  };

  it("is an icon in the editor's control bar, and checks an empty statement on the press", () => {
    renderWithProviders(<SqlEditorPanel {...props} sqlText="" />);
    const button = screen.getByTestId("sql-convert-api");
    expect(button).toHaveAttribute("aria-label", "Convert to API");
    expect(screen.getByTestId("sql-editor-canvas-bar")).toContainElement(button);
    expect(button).toBeEnabled();
    fireEvent.click(button);
    expect(screen.getByText("Required")).toBeInTheDocument();
    expect(screen.queryByTestId("sql-convert-modal")).toBeNull();
    expect(convertSql).not.toHaveBeenCalled();
  });

  it("converts the editor's statement as the acting role", async () => {
    convertSql.mockResolvedValue(CONVERSION);
    renderWithProviders(
      <SqlEditorPanel {...props} sqlText="  select id from sales.orders limit 5 " />,
    );
    fireEvent.click(screen.getByTestId("sql-convert-api"));
    await waitFor(() =>
      expect(convertSql).toHaveBeenCalledWith("select id from sales.orders limit 5", "analyst"),
    );
    expect(await screen.findByTestId("sql-convert-modal")).toBeInTheDocument();
  });
});
