// Copyright (c) 2026 Kenneth Stott
// Canary: 2d6a8f13-9b4c-4e70-a1d5-f7c3e0b9a246
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2428: the Admin Dashboard at a glance. A one-line description and a 24 h | 7 d | 30 d period
// switch; System health as one tile per component, each with its status and a link to its detail;
// Model cards that lead to their pages; Use cards for the chosen period, which the switch changes.

import { describe, it, expect, vi, beforeEach } from "vitest";
import { fireEvent, render, screen, waitFor, within } from "../test-utils/render";
import i18n from "../i18n";
import { AdminDashboard } from "../components/admin/dashboard/AdminDashboard";
import type { DashboardPeriod, DashboardUsage, ProtocolHealth } from "../api/admin";

const t = i18n.getFixedT("en");

const auth = { capabilities: [] as string[] };
vi.mock("../context/AuthContext", () => ({ useAuth: () => auth }));

const protocols: ProtocolHealth[] = [
  { name: "pgwire", status: "running", port: 5433, path: null },
  { name: "Bolt", status: "down", port: 7687, path: null },
  { name: "REST", status: "disabled", port: null, path: "/data/rest" },
  { name: "GraphQL", status: "running", port: null, path: "/data/graphql" },
];

vi.mock("../hooks/useAdminOpsQueries", () => ({
  useSystemHealth: () => ({
    systemHealth: {
      engineConnected: true,
      engineWorkerCount: 2,
      engineActiveWorkers: 2,
      metadataPoolSize: 3,
      metadataPoolFree: 1,
      metadataDialect: "postgresql",
      cacheMode: "server",
      cacheConnected: false,
      protocols,
      mvRefreshLoopRunning: true,
    },
    refetch: vi.fn(),
  }),
}));

function usage(period: DashboardPeriod, count: number, prior: number): DashboardUsage {
  const hours = { "24h": 24, "7d": 168, "30d": 720 }[period];
  return {
    period,
    window_start: "2026-12-20T12:00:00+00:00",
    window_end: "2026-12-21T12:00:00+00:00",
    queries: {
      count,
      prior_count: prior,
      per_hour: Array.from({ length: hours }, (_, i) => ({
        hour: new Date(Date.UTC(2026, 11, 1) + i * 3_600_000).toISOString(),
        count: i === hours - 1 ? count : 0,
      })),
    },
    cache: {
      hit_rate: 0.5,
      prior_hit_rate: 0.4,
      most_missed: { query_hash: "abcdef0123456789", misses: 3, audit_id: 9 },
    },
    latency: { p95_ms: 200, prior_p95_ms: 100, slowest_source: { source: "pg", p95_ms: 400 } },
  };
}

const fetchDashboardUsage =
  vi.fn<(p: DashboardPeriod) => Promise<DashboardUsage | "audit_log_off">>();
vi.mock("../api/admin", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../api/admin")>()),
  fetchDashboardUsage: (p: DashboardPeriod) => fetchDashboardUsage(p),
  fetchMcpServer: () => new Promise(() => {}),
  fetchAuditedStatement: (id: number) => fetchAuditedStatement(id),
}));

const fetchAuditedStatement = vi.fn<(id: number) => Promise<string>>();

const counts = {
  sources: 4,
  domains: 2,
  tables: 30,
  views: 5,
  materializedViews: 2,
  relationships: 12,
  roles: 6,
  rlsRules: 3,
};

beforeEach(() => {
  auth.capabilities = [];
  fetchDashboardUsage.mockReset();
  fetchAuditedStatement.mockReset();
  fetchDashboardUsage.mockImplementation(async (p) =>
    p === "24h" ? usage("24h", 10, 5) : usage(p, 70, 0),
  );
});

describe("AdminDashboard", () => {
  it("is titled with a one-line description of what it shows", () => {
    render(<AdminDashboard counts={counts} />);
    expect(screen.getByTestId("dashboard-description")).toHaveTextContent(
      t("adminDashboard.description"),
    );
  });

  it("shows one System health tile per component, each with its status", () => {
    render(<AdminDashboard counts={counts} />);
    for (const key of ["engine", "metadata", "cache", "mv", "protocols"]) {
      expect(screen.getByTestId(`health-tile-${key}`)).toBeInTheDocument();
    }
    expect(screen.getByTestId("health-tile-engine-status")).toHaveTextContent(
      t("systemHealth.connected"),
    );
    expect(screen.getByTestId("health-tile-cache-status")).toHaveTextContent(
      t("systemHealth.serverUnreachable"),
    );
    expect(screen.getByTestId("health-tile-engine-link")).toHaveAttribute(
      "href",
      "/admin/federation-engine",
    );
  });

  it("names the stopped protocols on one tile, and a disabled one is not stopped", () => {
    render(<AdminDashboard counts={counts} />);
    const tile = within(screen.getByTestId("health-tile-protocols"));
    expect(tile.getByText(t("adminDashboard.protocolsStopped", { count: 1 }))).toBeInTheDocument();
    expect(tile.getByText("Bolt")).toBeInTheDocument();
    expect(screen.getByTestId("health-tile-protocols")).not.toHaveTextContent("REST");
  });

  it("gives each status dot a lightness of its own, not only a colour", () => {
    render(<AdminDashboard counts={counts} />);
    const ok = screen
      .getByTestId("health-tile-engine-status")
      .querySelector("[data-status]") as HTMLElement;
    const down = screen
      .getByTestId("health-tile-cache-status")
      .querySelector("[data-status]") as HTMLElement;
    expect(ok.dataset.status).toBe("ok");
    expect(down.dataset.status).toBe("down");
    expect(ok.style.background).toContain("green-8");
    expect(down.style.background).toContain("red-3");
  });

  it("keeps the full System health table reachable from the tiles", async () => {
    render(<AdminDashboard counts={counts} />);
    fireEvent.click(screen.getByTestId("health-tile-protocols-link"));
    expect(
      await screen.findByRole("columnheader", { name: t("systemHealth.colComponent") }),
    ).toBeVisible();
  });

  it("shows each model count as a card leading to its page", () => {
    render(<AdminDashboard counts={counts} />);
    expect(screen.getByTestId("stat-card-Sources")).toHaveAttribute("href", "/sources");
    expect(screen.getByTestId("stat-card-Sources-figure")).toHaveTextContent("4");
    expect(screen.getByTestId("stat-card-Views-materialized")).toHaveTextContent(
      t("adminDashboard.materialized", { count: 2 }),
    );
    expect(screen.getByTestId("stat-card-RLS Rules")).toHaveAttribute("href", "/security/rls");
  });

  it("shows the Use cards for 24 h, and choosing 7 d updates them to the last 7 days", async () => {
    render(<AdminDashboard counts={counts} />);
    expect(await screen.findByTestId("use-queries-figure")).toHaveTextContent("10");
    expect(screen.getByTestId("use-queries-change")).toHaveTextContent(
      t("adminDashboard.changePct", { change: "+100", period: t("adminDashboard.period.24h") }),
    );
    expect(screen.getByTestId("use-queries-bars")).toHaveAttribute("data-bars", "24");
    fireEvent.click(screen.getByText(t("adminDashboard.period.7d")));
    await waitFor(() => expect(fetchDashboardUsage).toHaveBeenLastCalledWith("7d"));
    await waitFor(() => expect(screen.getByTestId("use-queries-figure")).toHaveTextContent("70"));
    expect(screen.getByTestId("use-queries-bars")).toHaveAttribute("data-bars", "168");
    // no queries before: the change is not invented
    expect(screen.getByTestId("use-queries-change")).toHaveTextContent(
      t("adminDashboard.noPrior", { period: t("adminDashboard.period.7d") }),
    );
  });

  it("colours a slower p95 as bad and a higher hit rate as good", async () => {
    render(<AdminDashboard counts={counts} />);
    const p95 = await screen.findByTestId("use-p95-change");
    expect(p95).toHaveTextContent(
      t("adminDashboard.changePct", { change: "+100", period: t("adminDashboard.period.24h") }),
    );
    expect(p95.getAttribute("style") ?? p95.className).toMatch(/red/);
    const cache = screen.getByTestId("use-cache-change");
    expect(cache.getAttribute("style") ?? cache.className).toMatch(/green/);
    expect(screen.getByTestId("use-p95-slowest")).toHaveTextContent("pg");
    expect(screen.getByTestId("use-cache-most-missed")).toHaveTextContent("abcdef012345");
  });

  it("says there is no data while the query audit log is off, never 0", async () => {
    fetchDashboardUsage.mockResolvedValue("audit_log_off");
    render(<AdminDashboard counts={counts} />);
    expect(await screen.findByTestId("use-audit-log-off")).toHaveTextContent(
      t("adminDashboard.auditLogOff"),
    );
    expect(screen.queryByTestId("use-queries-figure")).toBeNull();
  });

  it("draws no change line for a measure the period has no figure for", async () => {
    fetchDashboardUsage.mockResolvedValue({
      ...usage("24h", 0, 5),
      cache: { hit_rate: null, prior_hit_rate: 0.4, most_missed: null },
      latency: { p95_ms: null, prior_p95_ms: 100, slowest_source: null },
    });
    render(<AdminDashboard counts={counts} />);
    expect(await screen.findByTestId("use-p95-figure")).toHaveTextContent(
      t("adminDashboard.noData"),
    );
    expect(screen.queryByTestId("use-p95-change")).toBeNull();
    expect(screen.queryByTestId("use-cache-change")).toBeNull();
  });

  it("names the most-missed query by its text to a viewer the audit log tells it to", async () => {
    auth.capabilities = ["view_governance"];
    fetchAuditedStatement.mockResolvedValue("SELECT * FROM pets");
    render(<AdminDashboard counts={counts} />);
    await waitFor(() =>
      expect(screen.getByTestId("use-cache-most-missed")).toHaveTextContent("SELECT * FROM pets"),
    );
    expect(fetchAuditedStatement).toHaveBeenCalledWith(9);
  });

  it("names it by its hash to a viewer the audit log does not tell the text to", async () => {
    auth.capabilities = ["view_governance"];
    fetchAuditedStatement.mockRejectedValue(Object.assign(new Error("nope"), { status: 404 }));
    render(<AdminDashboard counts={counts} />);
    await waitFor(() => expect(fetchAuditedStatement).toHaveBeenCalled());
    expect(await screen.findByTestId("use-cache-most-missed")).toHaveTextContent("abcdef012345");
  });

  it("does not read the text without view_governance", async () => {
    render(<AdminDashboard counts={counts} />);
    expect(await screen.findByTestId("use-cache-most-missed")).toHaveTextContent("abcdef012345");
    expect(fetchAuditedStatement).not.toHaveBeenCalled();
  });

  it("keeps the MCP server panel below, collapsed", () => {
    render(<AdminDashboard counts={counts} />);
    expect(screen.getByTestId("mcp-server-panel")).toBeInTheDocument();
  });
});
