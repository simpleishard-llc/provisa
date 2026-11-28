// Copyright (c) 2026 Kenneth Stott
// Canary: 97d1a91a-5751-4a22-9ad6-ab3458f358bb
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// A registered source's panel reads its settings as its edit form has them: every field a
// registered source's form shows, the description it has (none is not filled in for it), a
// REQ-2366: a long source detail panel groups its sections into tabs. Overview (name, type,
// connection, status) is first and open by default; the kind's own settings, such as a profiler's
// drift and dependence settings, are a tab of their own; naming and allowed domains are Governance.
// The open tab is in the address, so a reload opens the same tab; edit mode keeps the same tabs.

import { describe, it, expect, vi } from "vitest";
import { render, screen, waitFor, within } from "../../test-utils/render";
import userEvent from "@testing-library/user-event";
import { useLocation } from "react-router-dom";
import type { Source } from "../../types/admin";

vi.mock("../../api/admin", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../../api/admin")>()),
  fetchSettings: vi.fn().mockResolvedValue({
    redirect: { enabled: false, threshold: 10000, default_format: "json", ttl: 3600 },
    sampling: { default_sample_size: 1000 },
    cache: { default_ttl: 300 },
    naming: { domain_prefix: false, convention: "none" },
  }),
  fetchSourceReach: vi.fn().mockResolvedValue(null),
}));

vi.mock("../../context/AuthContext", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../../context/AuthContext")>()),
  useAuth: () => ({
    role: "admin",
    selectedRoles: ["admin"],
    capabilities: ["admin"],
    domainAccess: ["*"],
  }),
}));

let SOURCES: Source[] = [];

vi.mock("../../hooks/useAdminQueries", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../../hooks/useAdminQueries")>()),
  useSources: () => ({ sources: SOURCES, loading: false, refetch: vi.fn().mockResolvedValue({}) }),
  useDomains: () => ({ domains: [], loading: false, refetch: vi.fn() }),
  useTables: () => ({ tables: [], loading: false, refetch: vi.fn() }),
}));

import { SourcesPage } from "../SourcesPage";

// The demo's Data Profiler, as config/provisa-install.yaml registers it.
const DEMO_PROFILER = {
  id: "demo-profiler",
  type: "data_profiler",
  host: "",
  port: 0,
  database: "",
  username: "",
  description: "Nightly profile of the pet store's tables",
  cacheEnabled: true,
  cacheTtl: null,
  allowedDomains: [],
  changeSignal: "ttl",
  mappingJson: JSON.stringify({
    cron: "0 2 * * *",
    low_cardinality_max: 100,
    drift_window: 7,
    drift_season: "none",
    drift_distance: 3.0,
    drift_slope: 3.0,
    drift_ks: 0.2,
    drift_psi: 0.25,
    correlation_max_columns: 20,
    joint_max_distinct: 20,
    category_max_columns: 10,
    classification_sample: 500,
  }),
  setupOutcomes: { tables: null, relationships: null, query: null, decidedAt: null },
} as unknown as Source;

function Address() {
  const location = useLocation();
  return <output data-testid="address">{location.search}</output>;
}

function page(entry: string) {
  return render(
    <>
      <SourcesPage />
      <Address />
    </>,
    { initialEntries: [entry] },
  );
}

const panel = () => screen.getByTestId("source-read");
const tabNames = () =>
  screen
    .getAllByRole("tab")
    .map((tab) => tab.getAttribute("data-testid")?.replace("source-section-", ""));

describe("REQ-2366: the source detail panel in tabs", () => {
  it("opens the demo profiler on Overview; its Settings tab shows Drift and Dependence", async () => {
    SOURCES = [DEMO_PROFILER];
    page("/sources");
    await userEvent.click(await screen.findByTestId("sources-row-demo-profiler"));
    await screen.findByTestId("source-read");
    expect(tabNames()).toEqual(["overview", "settings", "load", "governance", "tables"]);
    expect(screen.getByTestId("source-section-overview")).toHaveAttribute("aria-selected", "true");
    // Overview holds what the source is, not the kind's settings.
    expect(within(panel()).queryByText("Drift")).toBeNull();
    expect(within(panel()).queryByText("Dependence between columns")).toBeNull();

    await userEvent.click(screen.getByTestId("source-section-settings"));
    expect(screen.getByTestId("source-section-settings")).toHaveAttribute("aria-selected", "true");
    expect(within(panel()).getByText("Drift")).toBeInTheDocument();
    expect(within(panel()).getByText("Dependence between columns")).toBeInTheDocument();
    // The tab is in the address: a deep link.
    expect(
      new URLSearchParams(screen.getByTestId("address").textContent ?? "").get("section"),
    ).toBe("settings");
  });

  it("opens the tab the address names, as a reload does", async () => {
    SOURCES = [DEMO_PROFILER];
    page("/sources?expanded=demo-profiler&section=settings");
    await screen.findByTestId("source-read");
    await waitFor(() =>
      expect(screen.getByTestId("source-section-settings")).toHaveAttribute(
        "aria-selected",
        "true",
      ),
    );
    expect(within(panel()).getByText("Drift")).toBeInTheDocument();
    expect(within(panel()).getByText("Dependence between columns")).toBeInTheDocument();
  });

  it("keeps the same tabs in edit mode", async () => {
    SOURCES = [DEMO_PROFILER];
    page("/sources?expanded=demo-profiler&section=settings");
    await screen.findByTestId("source-read");
    await userEvent.click(screen.getByTestId("source-detail-edit"));
    await screen.findByTestId("profiler-drift_ks-input");
    expect(tabNames()).toEqual(["overview", "settings", "load", "governance", "tables"]);
    expect(screen.getByTestId("source-section-settings")).toHaveAttribute("aria-selected", "true");
    await userEvent.click(screen.getByTestId("source-section-overview"));
    await waitFor(() => expect(screen.queryByTestId("profiler-drift_ks-input")).toBeNull());
  });

  it("puts a file crawler's Excel hints on its Settings tab", async () => {
    SOURCES = [
      {
        ...DEMO_PROFILER,
        id: "drops",
        type: "files",
        path: "s3://bucket/drops/**",
        mappingJson: null,
      } as unknown as Source,
    ];
    page("/sources?expanded=drops");
    await screen.findByTestId("source-read");
    expect(tabNames()).toContain("settings");
    expect(within(panel()).queryByText("Excel tables")).toBeNull();
    await userEvent.click(screen.getByTestId("source-section-settings"));
    expect(within(panel()).getByText("Excel tables")).toBeInTheDocument();
  });
});
