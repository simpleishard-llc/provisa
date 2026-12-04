// Copyright (c) 2026 Kenneth Stott
// Canary: 3e3a8b86-a2c9-487d-94d8-80a26b309864
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-1319: a metric's detail draws a Query it line, one link per surface the metric is served on
// to the acting role. Choosing one asks for the grain and filter, both optional, then opens that
// surface's Explore tab with the metric's query filled in and run.

import { describe, expect, it, vi } from "vitest";
import userEvent from "@testing-library/user-event";
import type { ReactElement } from "react";
import { Route, Routes, useLocation } from "react-router-dom";
import { render, screen } from "../../../test-utils/render";
import type { ServedCommand } from "../../../components/commands/commandQueries";
import { MetricQueryLinks } from "../MetricQueryLinks";

const QUERY_METRIC: ServedCommand = {
  command: "provisa.query_metric",
  domain_id: "meta",
  impl_kind: "builtin",
  graphql_root: "Query",
  graphql_field: "provisaQueryMetric",
  names: {
    sql: "provisa.query_metric",
    cypher: "provisa.query_metric",
    rest: "provisa.query_metric",
    mcp: null,
    grpc: "provisa_query_metric",
  },
};

const surfaces = vi.hoisted(() => ({ commands: [] as unknown[] }));
vi.mock("../../../components/relationships/useRelationshipSurfaces", () => ({
  useRelationshipSurfaces: () => ({
    reader: null,
    graph: { commands: surfaces.commands },
    vocabulary: null,
    odata: null,
  }),
}));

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
const METRIC = "fact_pet_inquiries_id_count";

const links = () =>
  [...screen.getByTestId("metric-query-links").querySelectorAll("[data-testid]")]
    .map((el) => el.getAttribute("data-testid") ?? "")
    .filter((id) => id.startsWith("metric-query-"))
    .map((id) => id.slice("metric-query-".length));

describe("a metric's Query it line", () => {
  it("links every surface that serves the metric to the role, none on SPARQL or OData", () => {
    surfaces.commands = [QUERY_METRIC];
    routed(<MetricQueryLinks metric={METRIC} actingRole="analyst" />);
    // GraphQL needs the role's schema to select what the command answers; it is not read here.
    expect(links()).toEqual(["cypher", "sql", "rest", "grpc", "jsonapi", "mcp"]);
  });

  it("links SQL and MCP alone to a role not served provisa.query_metric", () => {
    surfaces.commands = [];
    routed(<MetricQueryLinks metric={METRIC} actingRole="analyst" />);
    expect(links()).toEqual(["sql", "mcp"]);
  });

  it("draws nothing without an acting role", () => {
    surfaces.commands = [QUERY_METRIC];
    routed(<MetricQueryLinks metric={METRIC} actingRole={null} />);
    expect(screen.queryByTestId("metric-query-links")).toBeNull();
  });

  it("asks for the grain and filter, then opens SQL reading the metric at that grain", async () => {
    surfaces.commands = [QUERY_METRIC];
    routed(<MetricQueryLinks metric={METRIC} actingRole="analyst" />);
    await userEvent.click(screen.getByTestId("metric-query-sql"));
    expect(screen.getByRole("dialog")).toHaveTextContent(`${METRIC} in SQL`);
    expect(screen.queryByTestId("opened")).toBeNull();
    await userEvent.type(screen.getByTestId("command-arg-dimensions"), "species");
    await userEvent.type(screen.getByTestId("command-arg-filters"), "species <> 'fish'");
    await userEvent.click(screen.getByTestId("command-args-open"));
    expect(opened()).toEqual({
      to: "/sql",
      state: {
        sql: `SELECT species, value FROM metrics.${METRIC} WHERE species <> 'fish' GROUP BY species`,
        autoRun: true,
      },
    });
  });

  it("opens Cypher calling provisa.query_metric for the grand total when nothing is given", async () => {
    surfaces.commands = [QUERY_METRIC];
    routed(<MetricQueryLinks metric={METRIC} actingRole="analyst" />);
    await userEvent.click(screen.getByTestId("metric-query-cypher"));
    await userEvent.click(screen.getByTestId("command-args-open"));
    expect(opened()).toEqual({
      to: "/graph",
      state: { query: `CALL provisa.query_metric('${METRIC}', '')` },
    });
  });

  it("asks the MCP chat to run the metric's SQL read", async () => {
    surfaces.commands = [QUERY_METRIC];
    routed(<MetricQueryLinks metric={METRIC} actingRole="analyst" />);
    await userEvent.click(screen.getByTestId("metric-query-mcp"));
    await userEvent.click(screen.getByTestId("command-args-open"));
    expect(opened()).toEqual({
      to: "/explore",
      state: {
        mcpQuestion: `Call the run_sql tool with these arguments: {"sql":"SELECT value FROM metrics.${METRIC}"}`,
      },
    });
  });
});
