// Copyright (c) 2026 Kenneth Stott
// Canary: ebd52558-0e42-448a-965a-1073c49202ae
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// The admin page's settings read: only the tabs that use the settings make it, and one that fails
// is shown in the page's own place (PageErrorBoundary), not dropped as an unhandled rejection.

import { describe, it, expect, vi, beforeEach, afterEach } from "vitest";
import { screen } from "@testing-library/react";
import { render } from "../../test-utils/render";

// One object per hook, the same on every render: the page derives state from these in effects.
const hooks = vi.hoisted(() => ({
  sources: { loading: false, sources: [] },
  domains: { loading: false, domains: [] },
  tables: { loading: false, tables: [] },
  relationships: { loading: false, relationships: [] },
  rls: { loading: false, rlsRules: [] },
  roles: { roles: [] },
}));

vi.mock("../../hooks/useAdminQueries", async (orig) => ({
  ...(await orig<typeof import("../../hooks/useAdminQueries")>()),
  useSources: () => hooks.sources,
  useDomains: () => hooks.domains,
  useTables: () => hooks.tables,
  useRelationships: () => hooks.relationships,
  useRoles: () => hooks.roles,
}));
vi.mock("../../hooks/useSecurityQueries", async (orig) => ({
  ...(await orig<typeof import("../../hooks/useSecurityQueries")>()),
  useRLSRules: () => hooks.rls,
}));

vi.mock("../../context/AuthContext", () => ({
  useAuth: () => ({ role: null, capabilities: [], selectedRoles: [], activeOrgId: "acme" }),
}));

vi.mock("../../api/admin", async (orig) => ({
  ...(await orig<typeof import("../../api/admin")>()),
  fetchSettings: vi.fn(),
}));
vi.mock("../../api/secrets", async (orig) => ({
  ...(await orig<typeof import("../../api/secrets")>()),
  fetchSecrets: vi.fn(async () => ({
    provider: { key: "provisa", label: "Provisa", writable: true },
    secrets: [],
  })),
}));

import { fetchSettings } from "../../api/admin";
import { PageErrorBoundary } from "../../components/PageErrorBoundary";
import { AdminPage } from "../AdminPage";

function open(path: string) {
  render(
    <PageErrorBoundary>
      <AdminPage />
    </PageErrorBoundary>,
    { initialEntries: [path] },
  );
}

describe("the admin page's settings read", () => {
  beforeEach(() => {
    vi.mocked(fetchSettings).mockReset();
    vi.mocked(fetchSettings).mockRejectedValue(new Error("Settings fetch failed (404)"));
    // React and the boundary both log the error the page throws.
    vi.spyOn(console, "error").mockImplementation(() => {});
  });
  afterEach(() => vi.restoreAllMocks());

  it("is not made for a tab that reads none of them", async () => {
    open("/admin/my-secrets");
    expect(await screen.findByTestId("my-secrets-tab")).toBeInTheDocument();
    expect(fetchSettings).not.toHaveBeenCalled();
    expect(screen.queryByTestId("page-error")).not.toBeInTheDocument();
  });

  it("shows its failure on a tab that needs them", async () => {
    open("/admin/platform-observability");
    expect(await screen.findByTestId("page-error-message")).toHaveTextContent(
      "Settings fetch failed (404)",
    );
  });
});
