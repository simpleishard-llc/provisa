// Copyright (c) 2026 Kenneth Stott
// Canary: 6f1c9d42-8a3b-4e57-b2d0-91e4c7a5f368
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2291: while exactly one platform administrator exists, the admin overview shows the standing
// warning /health carries, naming the invite-into-root-then-assign fix. Two or more: no warning.
// REQ-2428 (1): these are the Admin Dashboard's Needs attention items, each with the action that
// resolves it; the section is absent when nothing needs attention.

import { describe, it, expect, vi, beforeEach } from "vitest";
import { render, screen, waitFor } from "../test-utils/render";
import i18n from "../i18n";
import { NeedsAttention } from "../components/admin/dashboard/NeedsAttention";
import type { DeploymentWarning } from "../api/admin";

const t = i18n.getFixedT("en");

const auth = { capabilities: ["cross_org"] as string[] };
vi.mock("../context/AuthContext", () => ({ useAuth: () => auth }));

const fetchDeploymentWarnings = vi.fn<() => Promise<DeploymentWarning[] | null>>();
vi.mock("../api/admin", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../api/admin")>()),
  fetchDeploymentWarnings: () => fetchDeploymentWarnings(),
}));

const SINGLE = { code: "single_platform_admin", message: "one administrator" };

beforeEach(() => {
  auth.capabilities = ["cross_org"];
  fetchDeploymentWarnings.mockReset();
});

describe("NeedsAttention", () => {
  it("warns while exactly one platform administrator exists, naming the fix", async () => {
    fetchDeploymentWarnings.mockResolvedValue([SINGLE]);
    render(<NeedsAttention />);
    const warning = await screen.findByTestId("single-platform-admin-warning");
    expect(warning).toHaveTextContent(t("systemHealth.singleAdminTitle"));
    expect(warning).toHaveTextContent(
      "invite them into the root org, then assign them platform_admin there",
    );
  });

  it("lists the warning under Needs attention with Add an admin, leading to the orgs list", async () => {
    fetchDeploymentWarnings.mockResolvedValue([SINGLE]);
    render(<NeedsAttention />);
    const section = await screen.findByTestId("needs-attention");
    expect(section).toHaveTextContent(t("adminDashboard.needsAttention"));
    const action = screen.getByTestId("single-platform-admin-warning-action");
    expect(action).toHaveTextContent(t("adminDashboard.addAnAdmin"));
    expect(action).toHaveAttribute("href", "/admin/orgs");
  });

  it("draws no Needs attention section when nothing needs attention", async () => {
    fetchDeploymentWarnings.mockResolvedValue([]);
    render(<NeedsAttention />);
    await waitFor(() => expect(fetchDeploymentWarnings).toHaveBeenCalled());
    expect(screen.queryByTestId("needs-attention")).toBeNull();
  });

  it("shows nothing when the deployment carries no warning", async () => {
    fetchDeploymentWarnings.mockResolvedValue([]);
    render(<NeedsAttention />);
    await waitFor(() => expect(fetchDeploymentWarnings).toHaveBeenCalled());
    expect(screen.queryByTestId("single-platform-admin-warning")).toBeNull();
  });

  it("is not shown to, nor read for, an administrator who cannot act on it", () => {
    auth.capabilities = ["user_management"];
    fetchDeploymentWarnings.mockResolvedValue([SINGLE]);
    render(<NeedsAttention />);
    expect(fetchDeploymentWarnings).not.toHaveBeenCalled();
    expect(screen.queryByTestId("single-platform-admin-warning")).toBeNull();
  });

  it("says that queries run unrecorded, or are refused, while the audit store is down", async () => {
    fetchDeploymentWarnings.mockResolvedValue([
      { code: "audit_store_down", message: "" },
      { code: "audit_records_missing", message: "" },
      { code: "audit_kept_records", message: "" },
    ]);
    render(<NeedsAttention />);
    expect(await screen.findByTestId("audit-store-down-warning")).toHaveTextContent(
      t("systemHealth.auditStoreDownBody"),
    );
    expect(screen.getByTestId("audit-records-missing-warning")).toHaveTextContent(
      t("systemHealth.auditMissingBody"),
    );
    expect(screen.getByTestId("audit-kept-records-warning")).toHaveTextContent(
      t("systemHealth.auditKeptBody"),
    );
    expect(screen.queryByTestId("single-platform-admin-warning")).toBeNull();
  });
});
