// Copyright (c) 2026 Kenneth Stott
// Canary: 17ddd0ca-dada-4fa7-ad82-5ca22580aafb
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2367: the Sources page holds 10,000 sources and draws one page of rows; its filter and sort
// run over all of them.

import { describe, it, expect, vi } from "vitest";
import { fireEvent, render, screen } from "../../test-utils/render";
import type { Source } from "../../types/admin";

const COUNT = 10_000;
const SOURCES: Source[] = Array.from({ length: COUNT }, (_, i) => ({
  id: `src_${String(i).padStart(5, "0")}`,
  type: "postgresql",
  host: "db.example",
  port: 5432,
  database: "app",
  username: "reader",
  dialect: "postgres",
  isSystem: false,
  withdrawn: false,
  indexesUnread: null,
  setupOutcomes: { tables: "registered", relationships: "found", query: "done", decidedAt: null },
  cacheEnabled: false,
  cacheTtl: null,
  replicate: null,
  region: null,
  loadProtected: false,
  offPeakWindow: null,
  offPeakTz: "UTC",
  sentinelPath: null,
  downloadFrom: null,
  freshnessGate: false,
  approvalHook: false,
  maxLiveConcurrency: null,
  gqlNamingConvention: null,
  path: null,
  allowedDomains: [],
  description: `source number ${i}`,
  changeSignal: "none",
  rowFetchByKeys: false,
}));

vi.mock("../../api/admin", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../../api/admin")>()),
  fetchSettings: vi.fn().mockResolvedValue({
    redirect: { enabled: false, threshold: 10000, default_format: "json", ttl: 3600 },
    sampling: { default_sample_size: 1000 },
    cache: { default_ttl: 300 },
    naming: { domain_prefix: false, convention: "none" },
  }),
  fetchSourceReach: vi.fn().mockResolvedValue({ engine: "duckdb", engines: [] }),
}));

vi.mock("../../context/AuthContext", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../../context/AuthContext")>()),
  useAuth: () => ({
    role: "admin",
    selectedRoles: ["admin"],
    capabilities: ["source_registration"],
    domainAccess: ["*"],
  }),
}));

vi.mock("../../hooks/useAdminQueries", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../../hooks/useAdminQueries")>()),
  useSources: () => ({ sources: SOURCES, loading: false, refetch: vi.fn().mockResolvedValue({}) }),
  useDomains: () => ({ domains: [], loading: false, refetch: vi.fn() }),
  useTables: () => ({ tables: [], loading: false, refetch: vi.fn() }),
}));

import { SourcesPage } from "../SourcesPage";

const rows = () => document.querySelectorAll("tbody tr.list-row");

describe("REQ-2367 SourcesPage with 10,000 sources", () => {
  it("draws at most one page of rows", async () => {
    render(<SourcesPage />);
    await screen.findByTestId("sources-pager");
    expect(rows().length).toBe(50);
    expect(screen.getByTestId("sources-pager")).toBeInTheDocument();
  });

  it("its filter finds a source on a later page", async () => {
    render(<SourcesPage />);
    await screen.findByTestId("sources-pager");
    expect(screen.queryByTestId("sources-row-src_09999")).toBeNull();
    fireEvent.change(screen.getByTestId("filter-input"), { target: { value: "src_09999" } });
    expect(screen.getByTestId("sources-row-src_09999")).toBeInTheDocument();
  });

  it("its sort orders across pages", async () => {
    render(<SourcesPage />);
    await screen.findByTestId("sources-pager");
    fireEvent.click(screen.getByTestId("sources-sort-id"));
    fireEvent.click(screen.getByTestId("sources-sort-id"));
    expect(rows()[0]).toHaveAttribute("data-testid", "sources-row-src_09999");
    expect(rows().length).toBe(50);
  });
});
