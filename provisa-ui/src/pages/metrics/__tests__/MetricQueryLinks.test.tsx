// Copyright (c) 2026 Kenneth Stott
// Canary: 3e3a8b86-a2c9-487d-94d8-80a26b309864
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-1319 (amended 2026-12-05): a metric's detail draws a Query it line, one link per surface the
// metric is served on to the acting role. Choosing one opens that surface's Explore tab with the
// metric's grand total filled in and run, with no arguments dialog
// (tests/fixtures/metric_query_examples.json, the examples the server compiles).

import { readFileSync } from "node:fs";
import { resolve } from "node:path";
import { beforeEach, describe, expect, it, vi } from "vitest";
import userEvent from "@testing-library/user-event";
import type { ReactElement } from "react";
import { Route, Routes, useLocation } from "react-router-dom";
import { render, screen } from "../../../test-utils/render";
import { RoleSchema, type MetaReader } from "../../../api/metaGraph";
import { bindViewer } from "../../../lib/browserStorage";
import type { ServedCommand } from "../../../components/commands/commandQueries";
import type { QueryLink } from "../../../components/relationships/relationshipQueries";
import { MetricQueryLinks } from "../MetricQueryLinks";

// REQ-2469: a person whose rights open every page the links lead to.
vi.mock("../../../context/AuthContext", () => ({
  useAuth: () => ({ capabilities: ["chat", "query_development"] }),
}));

const QUERY_METRIC: ServedCommand = {
  command: "provisa.query_metric",
  domain_id: "meta",
  impl_kind: "builtin",
  graphql_root: "Query",
  graphql_field: "m__provisaQueryMetric",
  names: {
    sql: "provisa.query_metric",
    cypher: "provisa.query_metric",
    rest: "provisa.query_metric",
    mcp: "query_metric",
    grpc: "provisa_query_metric",
  },
};

const EXAMPLES = JSON.parse(
  readFileSync(
    resolve(__dirname, "../../../../../tests/fixtures/metric_query_examples.json"),
    "utf8",
  ),
) as {
  links: Record<string, QueryLink>;
  grouped: { dimensions: string[]; links: Record<string, QueryLink> };
};

// The role's GraphQL schema: provisa.query_metric answers its rows as JSON, so it selects nothing.
const READER: MetaReader = {
  schema: new RoleSchema({
    __schema: {
      queryType: { name: "Query" },
      types: [
        {
          name: "Query",
          fields: [{ name: "m__provisaQueryMetric", type: { kind: "SCALAR", name: "JSON" } }],
        },
      ],
    },
  }),
  roots: new Map(),
};

const surfaces = vi.hoisted(() => ({ commands: [] as unknown[], reader: null as unknown }));
vi.mock("../../../components/relationships/useRelationshipSurfaces", () => ({
  useRelationshipSurfaces: () => ({
    reader: surfaces.reader,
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
// The metric's dimensions as the server states them (Metric.dimensions).
const DIMENSIONS = ["fact_pet_inquiries.species", "fact_pet_inquiries.inquired_on"];

const links = () =>
  [...screen.getByTestId("metric-query-links").querySelectorAll("[data-testid]")]
    .map((el) => el.getAttribute("data-testid") ?? "")
    .filter((id) => id.startsWith("metric-query-"))
    .map((id) => id.slice("metric-query-".length));

describe("a metric's Query it line", () => {
  beforeEach(() => {
    surfaces.reader = null;
  });

  it("links every surface that serves the metric to the role, none on SPARQL or OData", () => {
    surfaces.commands = [QUERY_METRIC];
    surfaces.reader = READER;
    routed(<MetricQueryLinks metric={METRIC} dimensions={DIMENSIONS} actingRole="analyst" />);
    expect(links()).toEqual(["cypher", "sql", "graphql", "rest", "grpc", "jsonapi", "mcp"]);
  });

  it("links GraphQL wherever the role is served provisa.query_metric's GraphQL field (REQ-1319)", () => {
    // Amended 2026-12-05: the field REST, gRPC and JSON:API are built on; a grand-total metric
    // like this one, whose SQL the REQ-2377 conversion answers no GraphQL for, keeps its link.
    surfaces.commands = [QUERY_METRIC];
    surfaces.reader = READER;
    routed(<MetricQueryLinks metric={METRIC} dimensions={DIMENSIONS} actingRole="analyst" />);
    expect(links()).toContain("graphql");
    expect(screen.queryByTestId("metric-graphql-error")).toBeNull();
  });

  it("links no GraphQL to a role served provisa.query_metric with no GraphQL field", () => {
    surfaces.commands = [{ ...QUERY_METRIC, graphql_root: null, graphql_field: null }];
    surfaces.reader = READER;
    routed(<MetricQueryLinks metric={METRIC} dimensions={DIMENSIONS} actingRole="analyst" />);
    expect(links()).not.toContain("graphql");
  });

  it("links SQL and MCP alone to a role not served provisa.query_metric", () => {
    surfaces.commands = [];
    routed(<MetricQueryLinks metric={METRIC} dimensions={DIMENSIONS} actingRole="analyst" />);
    expect(links()).toEqual(["sql", "mcp"]);
  });

  it("draws nothing without an acting role", () => {
    surfaces.commands = [QUERY_METRIC];
    routed(<MetricQueryLinks metric={METRIC} dimensions={DIMENSIONS} actingRole={null} />);
    expect(screen.queryByTestId("metric-query-links")).toBeNull();
  });

  it.each(["cypher", "sql", "graphql", "rest", "grpc", "jsonapi", "mcp"])(
    "opens %s with the metric's grand total at once, asking nothing",
    async (surface) => {
      surfaces.commands = [QUERY_METRIC];
      surfaces.reader = READER;
      routed(<MetricQueryLinks metric={METRIC} dimensions={DIMENSIONS} actingRole="analyst" />);
      await userEvent.click(screen.getByTestId(`metric-query-${surface}`));
      expect(screen.queryByRole("dialog")).toBeNull();
      expect(opened()).toEqual(EXAMPLES.links[surface]);
    },
  );

  it("opens SQL reading the metric's value alone, the grand total", async () => {
    surfaces.commands = [];
    routed(<MetricQueryLinks metric={METRIC} dimensions={DIMENSIONS} actingRole="analyst" />);
    await userEvent.click(screen.getByTestId("metric-query-sql"));
    expect(opened()).toEqual({
      to: "/sql",
      state: { sql: `SELECT value FROM metrics.${METRIC}`, autoRun: true },
    });
  });

  it("offers the grain as an optional picker of the server's dimensions", async () => {
    surfaces.commands = [QUERY_METRIC];
    routed(<MetricQueryLinks metric={METRIC} dimensions={DIMENSIONS} actingRole="analyst" />);
    const picker = screen.getByRole("combobox", { name: "Group by (optional)" });
    expect(screen.getByText("Pick none for one total row")).toBeInTheDocument();
    await userEvent.click(picker);
    const offered = (await screen.findAllByRole("option", { hidden: true })).map(
      (o) => o.textContent,
    );
    expect(offered).toEqual(DIMENSIONS);
  });

  it("labels a role-playing dimension readably and sends its path name (REQ-1319)", async () => {
    // order_date.dim_date.year: dim_date reached by more than one path, named by the path.
    surfaces.commands = [];
    const roles = ["order_date.dim_date.year", "ship_date.month_id.dim_month.month_name"];
    routed(<MetricQueryLinks metric={METRIC} dimensions={roles} actingRole="analyst" />);
    await userEvent.click(screen.getByRole("combobox", { name: "Group by (optional)" }));
    const offered = (await screen.findAllByRole("option", { hidden: true })).map(
      (o) => o.textContent,
    );
    expect(offered).toEqual([
      "dim_date.year (order_date)",
      "dim_month.month_name (ship_date → month_id)",
    ]);
    await userEvent.click(
      await screen.findByRole("option", { name: "dim_date.year (order_date)", hidden: true }),
    );
    await userEvent.click(screen.getByTestId("metric-query-sql"));
    expect(opened()).toEqual({
      to: "/sql",
      state: {
        sql:
          `SELECT order_date.dim_date.year, value FROM metrics.${METRIC} ` +
          "GROUP BY order_date.dim_date.year",
        autoRun: true,
      },
    });
  });

  it("draws no picker for a metric with no dimensions; its grand total still opens", async () => {
    surfaces.commands = [];
    routed(<MetricQueryLinks metric={METRIC} dimensions={[]} actingRole="analyst" />);
    expect(screen.queryByRole("combobox", { name: "Group by (optional)" })).toBeNull();
    await userEvent.click(screen.getByTestId("metric-query-sql"));
    expect(opened()).toEqual(EXAMPLES.links.sql);
  });

  it.each(["cypher", "sql", "graphql", "rest", "grpc", "jsonapi", "mcp"])(
    "opens %s grouped by the dimensions picked",
    async (surface) => {
      surfaces.commands = [QUERY_METRIC];
      surfaces.reader = READER;
      routed(<MetricQueryLinks metric={METRIC} dimensions={DIMENSIONS} actingRole="analyst" />);
      await userEvent.click(screen.getByRole("combobox", { name: "Group by (optional)" }));
      for (const dim of EXAMPLES.grouped.dimensions) {
        await userEvent.click(await screen.findByRole("option", { name: dim, hidden: true }));
      }
      await userEvent.click(screen.getByTestId(`metric-query-${surface}`));
      expect(opened()).toEqual(EXAMPLES.grouped.links[surface]);
    },
  );
});

describe("a metric's Group by, remembered for each metric (REQ-1319, amended 2026-12-25)", () => {
  const [SPECIES, INQUIRED_ON] = DIMENSIONS;
  const OTHER = "fact_visits_id_count";

  beforeEach(() => {
    surfaces.commands = [];
    surfaces.reader = null;
  });

  const page = (metric: string, dimensions: readonly string[] = DIMENSIONS) => (
    <Routes>
      <Route
        path="/"
        element={<MetricQueryLinks metric={metric} dimensions={dimensions} actingRole="analyst" />}
      />
      <Route path="*" element={<Opened />} />
    </Routes>
  );
  const pick = async (dimension: string) => {
    await userEvent.click(screen.getByRole("combobox", { name: "Group by (optional)" }));
    await userEvent.click(await screen.findByRole("option", { name: dimension, hidden: true }));
  };
  const openedSql = async () => {
    await userEvent.click(screen.getByTestId("metric-query-sql"));
    return opened().state.sql;
  };
  const grouped = (metric: string, dimension: string) =>
    `SELECT ${dimension}, value FROM metrics.${metric} GROUP BY ${dimension}`;

  it("keeps each metric's own as the panel moves between two metrics", async () => {
    const view = render(page(METRIC));
    await pick(SPECIES);
    view.rerender(page(OTHER));
    await pick(INQUIRED_ON);
    view.rerender(page(METRIC));
    expect(await openedSql()).toBe(grouped(METRIC, SPECIES));
    view.unmount();
    render(page(OTHER));
    expect(await openedSql()).toBe(grouped(OTHER, INQUIRED_ON));
  });

  it("remembers that it was cleared", async () => {
    const first = render(page(METRIC));
    await pick(SPECIES);
    first.unmount();
    const second = render(page(METRIC));
    await pick(SPECIES); // it is back, so picking it takes it out
    expect(await openedSql()).toBe(`SELECT value FROM metrics.${METRIC}`);
    second.unmount();
    render(page(METRIC));
    expect(await openedSql()).toBe(`SELECT value FROM metrics.${METRIC}`);
  });

  it("leaves out a dimension the metric no longer offers", async () => {
    const first = render(page(METRIC));
    await pick(SPECIES);
    await pick(INQUIRED_ON);
    first.unmount();
    render(page(METRIC, [INQUIRED_ON]));
    expect(await openedSql()).toBe(grouped(METRIC, INQUIRED_ON));
  });

  it("is each person's own in one browser", async () => {
    const first = render(page(METRIC));
    await pick(SPECIES);
    first.unmount();
    bindViewer("someone-else");
    render(page(METRIC));
    expect(await openedSql()).toBe(`SELECT value FROM metrics.${METRIC}`);
  });
});
