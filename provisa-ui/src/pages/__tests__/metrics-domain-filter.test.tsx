// Copyright (c) 2026 Kenneth Stott
// Canary: 1e6f4f54-cf43-43db-a307-b86d4d819589
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-1319 (amended 2026-12-04): a metric's domains are derived by the server from the tables it
// reads; the navbar's Domains filter shows a metric when any of its domains is selected, on the
// Metrics page and the Context group's read-only one. Editing it needs the edit right in every
// one of its domains.

import { noMetricLinks } from "../../test-utils/metricLinks";
import { describe, it, expect, vi, beforeEach } from "vitest";
import { render, screen } from "../../test-utils/render";
import userEvent from "@testing-library/user-event";
import type { Metric } from "../../types/admin";

function metric(name: string, domains: string[], isPublic = false): Metric {
  return {
    name,
    expression: "SUM(orders.amount)",
    datatype: "numeric",
    description: null,
    aiContext: null,
    visibleTo: ["*"],
    fromFact: null,
    term: null,
    dimensions: [],
    domains,
    owners: [],
    public: isPublic,
    ...noMetricLinks("SUM(orders.amount)"),
  };
}

const METRICS: Metric[] = [
  metric("revenue", ["sales"]),
  metric("billed", ["finance"]),
  metric("collected", ["finance", "sales"]),
  metric("headcount", ["hr"], true),
];

const auth = vi.hoisted(() => ({
  role: { id: "analyst" },
  domainAccess: ["*"] as string[],
  capabilities: [] as string[],
}));
vi.mock("../../context/AuthContext", () => ({ useAuth: () => auth }));

// The navbar's selection: sales checked of sales, finance and hr.
// One Set for every render, as the provider's state is: a new one each render re-runs every
// effect that depends on it, and one whose answer re-renders the page then runs without end.
const checkedDomains = vi.hoisted(() => new Set<string>(["sales"]));
vi.mock("../../context/DomainFilterContext", () => ({
  useDomainFilter: () => ({
    domains: ["sales", "finance", "hr"],
    checkedDomains,
    domainsEnabled: true,
    ensureDomainChecked: vi.fn(),
  }),
}));

vi.mock("../../hooks/useAdminQueries", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../../hooks/useAdminQueries")>()),
  useMetrics: () => ({ metrics: METRICS, loading: false, error: undefined, refetch: vi.fn() }),
  useTables: () => ({ tables: [], loading: false, error: undefined, refetch: vi.fn() }),
  useUpsertMetric: () => ({ upsertMetric: vi.fn(), loading: false }),
  useDeleteMetric: () => ({ deleteMetric: vi.fn(), loading: false }),
}));
vi.mock("../../api/glossary", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../../api/glossary")>()),
  listGlossaryTerms: vi.fn(async () => []),
}));

import { MetricsPage } from "../MetricsPage";

beforeEach(() => {
  auth.domainAccess = ["*"];
});

describe.each([false, true])(
  "the Metrics page (read-only: %s) under the navbar's Domains",
  (ro) => {
    it("shows a metric when any of its domains is selected", () => {
      render(<MetricsPage readOnly={ro} />);
      expect(screen.getByTestId("metrics-row-revenue")).toBeInTheDocument();
      expect(screen.getByTestId("metrics-row-collected")).toBeInTheDocument();
      expect(screen.queryByTestId("metrics-row-billed")).toBeNull();
    });

    it("REQ-2319: shows a public metric though none of its domains is selected", () => {
      render(<MetricsPage readOnly={ro} />);
      expect(screen.getByTestId("metrics-row-headcount")).toBeInTheDocument();
    });
  },
);

describe("editing a metric", () => {
  it("is disabled while one of its domains is out of the user's reach", async () => {
    auth.domainAccess = ["sales"];
    render(<MetricsPage />);
    await userEvent.click(screen.getByTestId("metrics-row-collected"));
    expect(screen.getByTestId("metric-detail-edit-collected")).toBeDisabled();
  });

  it("is offered when the user reaches every one of its domains", async () => {
    auth.domainAccess = ["sales", "finance"];
    render(<MetricsPage />);
    await userEvent.click(screen.getByTestId("metrics-row-collected"));
    expect(screen.getByTestId("metric-detail-edit-collected")).toBeEnabled();
  });
});
