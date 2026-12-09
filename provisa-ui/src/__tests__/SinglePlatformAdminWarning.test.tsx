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

import { describe, it, expect, vi, beforeEach } from "vitest";
import { render, screen, waitFor } from "../test-utils/render";
import i18n from "../i18n";
import { SinglePlatformAdminWarning } from "../components/admin/SinglePlatformAdminWarning";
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

describe("SinglePlatformAdminWarning", () => {
  it("warns while exactly one platform administrator exists, naming the fix", async () => {
    fetchDeploymentWarnings.mockResolvedValue([SINGLE]);
    render(<SinglePlatformAdminWarning />);
    const warning = await screen.findByTestId("single-platform-admin-warning");
    expect(warning).toHaveTextContent(t("systemHealth.singleAdminTitle"));
    expect(warning).toHaveTextContent(
      "invite them into the root org, then assign them platform_admin there",
    );
  });

  it("shows nothing when the deployment carries no warning", async () => {
    fetchDeploymentWarnings.mockResolvedValue([]);
    render(<SinglePlatformAdminWarning />);
    await waitFor(() => expect(fetchDeploymentWarnings).toHaveBeenCalled());
    expect(screen.queryByTestId("single-platform-admin-warning")).toBeNull();
  });

  it("is not shown to, nor read for, an administrator who cannot act on it", () => {
    auth.capabilities = ["user_management"];
    fetchDeploymentWarnings.mockResolvedValue([SINGLE]);
    render(<SinglePlatformAdminWarning />);
    expect(fetchDeploymentWarnings).not.toHaveBeenCalled();
    expect(screen.queryByTestId("single-platform-admin-warning")).toBeNull();
  });
});
