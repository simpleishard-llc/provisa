// Copyright (c) 2026 Kenneth Stott
// Canary: a7db411a-930d-4e95-af2b-563312ff7cae
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-1251: the org's panel lists its open requests to join, each with Approve and Deny, for the
// org the administrator is working in.

import { beforeEach, describe, expect, it, vi } from "vitest";
import { fireEvent, render, screen, waitFor } from "../../../test-utils/render";

const auth = vi.hoisted(() => ({
  multitenancy: true,
  activeOrgId: "acme",
  capabilities: [] as string[],
}));
vi.mock("../../../context/AuthContext", () => ({ useAuth: () => auth }));

vi.mock("@mantine/notifications", () => ({ notifications: { show: vi.fn() } }));

const org = (id: string, name: string) => ({
  id,
  name,
  created_by: null,
  created_at: "",
  isolated_engine: false,
  tier: null,
});
const request = (id: string, display_name: string | null, email_verified = true) => ({
  id,
  user_id: `fb-${id}`,
  email: `${id}@example.test`,
  display_name,
  email_verified,
  requested_at: "2026-12-30T12:00:00Z",
  expires_at: "2027-01-06T12:00:00Z",
});

vi.mock("../../../api/admin", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../../../api/admin")>()),
  fetchOrgs: vi.fn(),
  fetchInvites: vi.fn().mockResolvedValue([]),
  fetchOrgMembers: vi.fn().mockResolvedValue([]),
  fetchOrgJoinRequests: vi.fn(),
  decideOrgJoinRequest: vi.fn(),
}));

import { notifications } from "@mantine/notifications";
import {
  decideOrgJoinRequest,
  fetchOrgJoinRequests,
  fetchOrgMembers,
  fetchOrgs,
} from "../../../api/admin";
import { OrgsTab } from "../OrgsTab";

beforeEach(() => {
  localStorage.clear();
  auth.capabilities = ["cross_org", "user_management"];
  vi.mocked(notifications.show).mockClear();
  vi.mocked(fetchOrgs).mockResolvedValue([org("acme", "Acme"), org("beta", "Beta")]);
  vi.mocked(fetchOrgMembers).mockClear();
  vi.mocked(fetchOrgJoinRequests).mockReset();
  vi.mocked(fetchOrgJoinRequests).mockResolvedValue([
    request("jane", "Jane"),
    request("sol", null),
  ]);
  vi.mocked(decideOrgJoinRequest).mockReset();
  vi.mocked(decideOrgJoinRequest).mockResolvedValue(undefined);
});

async function open(orgId: string) {
  render(<OrgsTab title="Admin — Orgs" />);
  fireEvent.click(await screen.findByTestId(`org-row-${orgId}`));
  await screen.findByTestId(`org-members-${orgId}`);
}

describe("an org's requests to join in Admin > Orgs", () => {
  it("lists each open request with both actions", async () => {
    await open("acme");
    expect(await screen.findByTestId("org-join-request-jane")).toHaveTextContent("Jane");
    expect(screen.getByTestId("org-join-request-jane")).toHaveTextContent("jane@example.test");
    expect(screen.getByTestId("org-join-request-sol")).toHaveTextContent("sol@example.test");
    expect(
      screen.getByRole("button", { name: "Approve the request from Jane" }),
    ).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Deny the request from Jane" })).toBeInTheDocument();
  });

  it("marks an address nobody verified, under a name and standing alone", async () => {
    vi.mocked(fetchOrgJoinRequests).mockResolvedValue([
      request("jane", "Jane"),
      request("ceo", "CEO", false),
      request("sol", null, false),
    ]);
    await open("acme");
    for (const id of ["ceo", "sol"])
      expect(await screen.findByTestId(`org-join-request-${id}`)).toHaveTextContent(
        `${id}@example.testEmail not verified`,
      );
    expect(screen.getByTestId("org-join-request-jane")).not.toHaveTextContent("Email not verified");
  });

  it("approves one, and reads the members and the requests again", async () => {
    await open("acme");
    const approve = await screen.findByTestId("org-join-approve-jane");
    vi.mocked(fetchOrgJoinRequests).mockResolvedValue([request("sol", null)]);
    fireEvent.click(approve);
    await waitFor(() => expect(screen.queryByTestId("org-join-request-jane")).toBeNull());
    expect(decideOrgJoinRequest).toHaveBeenCalledExactlyOnceWith("acme", "jane", "approve");
    expect(fetchOrgMembers).toHaveBeenCalledTimes(2);
    expect(notifications.show).toHaveBeenCalledExactlyOnceWith({
      color: "green",
      message: "Jane is now a member",
    });
  });

  it("denies one, and the members are as they were", async () => {
    await open("acme");
    const deny = await screen.findByTestId("org-join-deny-sol");
    vi.mocked(fetchOrgJoinRequests).mockResolvedValue([]);
    fireEvent.click(deny);
    expect(await screen.findByText("No pending requests")).toBeInTheDocument();
    expect(decideOrgJoinRequest).toHaveBeenCalledExactlyOnceWith("acme", "sol", "deny");
    expect(fetchOrgMembers).toHaveBeenCalledTimes(1);
  });

  it("says why a decision was refused, and shows what is still open", async () => {
    vi.mocked(decideOrgJoinRequest).mockRejectedValue(
      new Error("This request to join was already decided"),
    );
    await open("acme");
    const approve = await screen.findByTestId("org-join-approve-jane");
    vi.mocked(fetchOrgJoinRequests).mockResolvedValue([request("sol", null)]);
    fireEvent.click(approve);
    await waitFor(() => expect(screen.queryByTestId("org-join-request-jane")).toBeNull());
    expect(notifications.show).toHaveBeenCalledExactlyOnceWith({
      color: "red",
      message: "This request to join was already decided",
    });
    await waitFor(() => expect(screen.getByTestId("org-join-approve-sol")).toBeEnabled());
  });

  it("asks nothing of an org the administrator is not working in", async () => {
    await open("beta");
    expect(fetchOrgJoinRequests).not.toHaveBeenCalled();
    expect(screen.queryByTestId("org-join-requests-beta")).toBeNull();
  });

  it("asks nothing for a platform administrator who does not act as the org's", async () => {
    auth.capabilities = ["cross_org", "platform_settings"];
    await open("acme");
    expect(fetchOrgJoinRequests).not.toHaveBeenCalled();
    expect(screen.queryByTestId("org-join-requests-acme")).toBeNull();
  });
});
