// Copyright (c) 2026 Kenneth Stott
// Canary: b3816325-d9da-4482-b7de-347e818c3c25
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-1263: personal access tokens are an account's credential. With no auth provider the viewer is
// the unsecured dev principal, which has no account, and GET /auth/tokens answers it with 401. The
// profile dialog offers the token section, and fetches the token list, only for a signed-in person.

import { describe, it, expect, vi, beforeEach } from "vitest";
import { render, screen } from "../test-utils/render";
import { UserProfileModal } from "../components/UserProfileModal";

const listSpy = vi.fn(async () => []);

vi.mock("../api/admin", () => ({
  updateProfile: vi.fn(async () => undefined),
  leaveOrg: vi.fn(async () => undefined),
  deleteAccount: vi.fn(async () => undefined),
  listPersonalAccessTokens: () => listSpy(),
  issuePersonalAccessToken: vi.fn(),
  revokePersonalAccessToken: vi.fn(),
}));

const auth = { devMode: false };

vi.mock("../context/AuthContext", () => ({
  useAuth: () => ({
    displayName: auth.devMode ? "admin" : "Me",
    email: auth.devMode ? null : "me@example.test",
    userId: auth.devMode ? "anonymous" : "uid-me",
    givenName: null,
    familyName: null,
    devMode: auth.devMode,
    availableRoles: [],
    assignments: [],
    capabilities: [],
    orgMemberships: [{ org_id: "acme", org_name: "Acme" }],
    activeOrgId: "acme",
    refresh: vi.fn(),
    rebind: vi.fn(),
  }),
}));

describe("UserProfileModal personal access tokens by auth mode", () => {
  beforeEach(() => {
    listSpy.mockClear();
  });

  it("neither shows nor fetches tokens for the unsecured dev principal", async () => {
    auth.devMode = true;
    render(<UserProfileModal onClose={() => {}} />);
    expect(await screen.findByTestId("profile-memberships")).toBeInTheDocument();
    expect(screen.queryByTestId("profile-tokens")).not.toBeInTheDocument();
    expect(listSpy).not.toHaveBeenCalled();
  });

  it("shows and fetches tokens for a signed-in person", async () => {
    auth.devMode = false;
    render(<UserProfileModal onClose={() => {}} />);
    expect(await screen.findByTestId("profile-tokens")).toBeInTheDocument();
    expect(listSpy).toHaveBeenCalledTimes(1);
  });
});
