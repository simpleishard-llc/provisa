// Copyright (c) 2026 Kenneth Stott
// Canary: 478bdd78-1bf9-481a-8012-26b5222d0f70
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2277 rule 16 on the Metrics pages: an empty list says what to do next with the one button
// that does it; the Context group's read-only page sends a viewer who may add metrics to the page
// that adds them, and tells one who may not which right does.

import { noMetricLinks } from "../../test-utils/metricLinks";
import { describe, it, expect, vi, beforeEach } from "vitest";
import userEvent from "@testing-library/user-event";
import { Route, Routes } from "react-router-dom";
import { render, screen } from "../../test-utils/render";
import type { Metric } from "../../types/admin";

const state = vi.hoisted(() => ({
  metrics: [] as Metric[],
  capabilities: [] as string[],
}));

vi.mock("../../context/AuthContext", () => ({
  useAuth: () => ({
    role: { id: "analyst" },
    domainAccess: ["*"],
    capabilities: state.capabilities,
  }),
}));

vi.mock("../../hooks/useAdminQueries", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../../hooks/useAdminQueries")>()),
  useMetrics: () => ({
    metrics: state.metrics,
    loading: false,
    error: undefined,
    refetch: vi.fn(),
  }),
  useTables: () => ({ tables: [], loading: false, error: undefined, refetch: vi.fn() }),
  useUpsertMetric: () => ({ upsertMetric: vi.fn(), loading: false }),
  useDeleteMetric: () => ({ deleteMetric: vi.fn(), loading: false }),
}));
vi.mock("../../api/glossary", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../../api/glossary")>()),
  listGlossaryTerms: vi.fn(async () => []),
}));

import { MetricsPage } from "../MetricsPage";

const REVENUE: Metric = {
  name: "revenue",
  expression: "SUM(orders.amount)",
  datatype: "numeric",
  description: null,
  aiContext: null,
  visibleTo: ["*"],
  fromFact: null,
  term: null,
  dimensions: [],
  domains: [],
  owners: [],
  public: true,
  ...noMetricLinks("SUM(orders.amount)"),
};

beforeEach(() => {
  state.metrics = [];
  state.capabilities = [];
});

describe("REQ-2277 rule 16: the Metrics list's empty state", () => {
  it("with no metric, says to add one and its button opens the new metric form", async () => {
    render(<MetricsPage />);
    const empty = screen.getByTestId("metrics-empty-state");
    expect(empty).toHaveTextContent("No metrics yet. Add one to define a measure");
    await userEvent.click(screen.getByTestId("metrics-empty-state-action"));
    expect(screen.getByTestId("metric-form")).toBeInTheDocument();
    // Its button would start the open form over: it is gone while the form is open.
    expect(screen.queryByTestId("metrics-empty-state")).toBeNull();
  });

  it("with the search leaving every metric out, its button clears the search", async () => {
    state.metrics = [REVENUE];
    render(<MetricsPage />, { initialEntries: ["/metrics?search=zzz"] });
    const action = screen.getByTestId("metrics-empty-state-action");
    expect(action).toHaveTextContent("Clear the search");
    await userEvent.click(action);
    expect(screen.getByTestId("metrics-row-revenue")).toBeInTheDocument();
  });

  it("read-only, to a viewer with create_view: its button opens the page that adds metrics", async () => {
    state.capabilities = ["create_view"];
    render(
      <Routes>
        <Route path="/context/metrics" element={<MetricsPage readOnly />} />
        <Route path="/metrics" element={<div data-testid="editable-metrics" />} />
      </Routes>,
      { initialEntries: ["/context/metrics"] },
    );
    await userEvent.click(screen.getByTestId("metrics-empty-state-action"));
    expect(screen.getByTestId("editable-metrics")).toBeInTheDocument();
  });

  it("read-only, to a viewer without create_view: no button, one line naming who can", () => {
    render(<MetricsPage readOnly />);
    expect(screen.queryByTestId("metrics-empty-state-action")).toBeNull();
    expect(screen.getByTestId("metrics-empty-state-reason")).toHaveTextContent(
      "A role with the create_view right adds metrics, under Data › Metrics.",
    );
  });
});
