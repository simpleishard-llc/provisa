// Copyright (c) 2026 Kenneth Stott
// Canary: 2f8b41d6-0a37-4c9e-b512-7d3e6a9c04f1
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-1302/1303/1304/1300: the team page's offboarding half. The server enforces every rule here
// (last-org_admin, typed confirmation); these tests pin the page's side of it — that it shows the
// roster with who holds org_admin, refuses to offer the removal or demotion that would strand the
// org, and gates deletion behind the download-then-retype ceremony.

import { describe, it, expect, vi, beforeEach } from "vitest";
import { render, screen, fireEvent, waitFor, within } from "../test-utils/render";
import i18n from "../i18n";
import { TeamPage } from "../pages/TeamPage";
import type { OrgMember } from "../api/admin";
import { expectFilterFindsEveryCell } from "../test-utils/listFilter";

const t = i18n.getFixedT("en");

const removeSpy = vi.fn(async () => undefined);
const grantSpy = vi.fn(async () => undefined);
const revokeAdminSpy = vi.fn(async () => undefined);
const deleteOrgSpy = vi.fn(async () => undefined);
const exportSpy = vi.fn(async () => "sources: []\n");
let mockMembers: OrgMember[] = [];
let mockMultitenancy = true;
// REQ-1327 (amended 2026-11-16): the org_admin acts on this page are shown to a holder of every
// right org_admin carries; user_management alone is not enough.
const ORG_ADMIN_CAPS = ["user_management", "org_settings", "table_registration"];
let mockCapabilities: string[] = ORG_ADMIN_CAPS;

vi.mock("../api/admin", () => ({
  // REQ-2076: the team page's Suspended access section reads the org's suspensions.
  fetchOrgSuspensions: () => Promise.resolve({ tokens: [], principals: [], events: [] }),
  liftOrgSuspension: () => Promise.resolve(),
  fetchAuditedStatement: () => Promise.resolve(""),
  ENV_POLICY_NONE: "none",
  ENV_POLICY_PER_VISITOR: "per_visitor",
  ENV_POLICY_SHARED: "shared",
  fetchInvites: () => Promise.resolve([]),
  createInvite: vi.fn(),
  revokeInvite: vi.fn(),
  fetchOrgMembers: () => Promise.resolve(mockMembers),
  removeOrgMember: (...a: unknown[]) => removeSpy(...(a as [])),
  grantOrgAdmin: (...a: unknown[]) => grantSpy(...(a as [])),
  revokeOrgAdmin: (...a: unknown[]) => revokeAdminSpy(...(a as [])),
  deleteOrg: (...a: unknown[]) => deleteOrgSpy(...(a as [])),
  exportOrgConfig: (...a: unknown[]) => exportSpy(...(a as [])),
  fetchOrgSettings: () =>
    Promise.resolve({ id: "acme", email_rule: null, auto_join: false, auto_join_role: null }),
  updateOrgSettings: vi.fn(),
  fetchMemberAttributes: () =>
    Promise.resolve([{ name: "region", value: "eu", source: "org", overridden: false }]),
  setMemberAttribute: vi.fn(),
  fetchGitId: () => Promise.resolve("bob-gh"),
  setGitId: vi.fn(),
  deleteMemberAttribute: vi.fn(),
  OrgError: class OrgError extends Error {},
}));

vi.mock("../context/AuthContext", () => ({
  useAuth: () => ({
    activeOrgId: "acme",
    userId: "uid-me",
    multitenancy: mockMultitenancy,
    capabilities: mockCapabilities,
  }),
}));

vi.mock("../hooks/useAdminQueries", () => ({
  useRoles: () => ({
    roles: [
      { id: "org_admin", capabilities: ORG_ADMIN_CAPS, effectiveCapabilities: ORG_ADMIN_CAPS },
      { id: "analyst", capabilities: ["query"], effectiveCapabilities: ["query"] },
    ],
  }),
}));

vi.mock("@mantine/notifications", () => ({ notifications: { show: vi.fn() } }));

function member(over: Partial<OrgMember>): OrgMember {
  return {
    user_id: "uid-x",
    email: "x@example.test",
    display_name: null,
    provider: "google",
    is_org_admin: false,
    ...over,
  };
}

/**
 * REQ-2277: a member's row only selects; what can be done to the member is in the head of the
 * panel the row opens.
 */
async function openMember(userId: string) {
  fireEvent.click(await screen.findByTestId(`team-member-${userId}`));
  await screen.findByTestId("team-members-split-panel");
}

/** The page reads the ?section= deep link, so it renders under a router as it does in the app. */
function renderTeamPage() {
  return render(<TeamPage />);
}

describe("TeamPage members filter", () => {
  beforeEach(() => {
    mockMultitenancy = true;
    mockCapabilities = ORG_ADMIN_CAPS;
    mockMembers = [
      member({
        user_id: "uid-ann",
        display_name: "Ann Lee",
        email: "ann@example.test",
        is_org_admin: true,
      }),
      member({ user_id: "uid-bob", email: "bob@example.test", provider: "okta" }),
    ];
  });

  it("finds each member by every text its row shows", async () => {
    renderTeamPage();
    await screen.findByTestId("team-member-uid-bob");
    await expectFilterFindsEveryCell(screen.getByTestId("team-members-filter"), () =>
      screen.getByTestId("team-members"),
    );
  });

  it("says nothing matches when the filter empties the list", async () => {
    renderTeamPage();
    await screen.findByTestId("team-member-uid-bob");
    fireEvent.change(screen.getByTestId("team-members-filter"), {
      target: { value: "no-such-person" },
    });
    expect(await screen.findByTestId("team-members-empty")).toHaveTextContent(
      "No members match the filter.",
    );
  });
});

describe("TeamPage offboarding", () => {
  beforeEach(() => {
    removeSpy.mockClear();
    grantSpy.mockClear();
    revokeAdminSpy.mockClear();
    deleteOrgSpy.mockClear();
    exportSpy.mockClear();
    mockMembers = [];
    mockMultitenancy = true;
    mockCapabilities = ORG_ADMIN_CAPS;
  });

  it("lists each member and says who holds org_admin", async () => {
    mockMembers = [
      member({ user_id: "uid-me", display_name: "Me", is_org_admin: true }),
      member({ user_id: "uid-bob", display_name: "Bob" }),
    ];
    renderTeamPage();

    const bob = await screen.findByTestId("team-member-uid-bob");
    expect(bob).toHaveTextContent("Bob");
    expect(bob).toHaveTextContent(t("teamPage.no"));
    expect(screen.getByTestId("team-member-uid-me")).toHaveTextContent(t("teamPage.yes"));
  });

  it("shows a member's git host username in their panel (REQ-1551)", async () => {
    mockMembers = [member({ user_id: "uid-bob" })];
    renderTeamPage();
    await openMember("uid-bob");
    await waitFor(() => expect(screen.getByTestId("git-id-input")).toHaveValue("bob-gh"));
  });

  it("promotes a member to org_admin", async () => {
    mockMembers = [
      member({ user_id: "uid-me", is_org_admin: true }),
      member({ user_id: "uid-bob" }),
    ];
    renderTeamPage();

    await openMember("uid-bob");
    fireEvent.click(await screen.findByTestId("team-panel-toggle-admin-uid-bob"));
    await waitFor(() => expect(grantSpy).toHaveBeenCalledWith("acme", "uid-bob"));
  });

  it("demotes a second org_admin, since the org keeps one", async () => {
    mockMembers = [
      member({ user_id: "uid-me", is_org_admin: true }),
      member({ user_id: "uid-bob", is_org_admin: true }),
    ];
    renderTeamPage();

    await openMember("uid-bob");
    fireEvent.click(await screen.findByTestId("team-panel-toggle-admin-uid-bob"));
    await waitFor(() => expect(revokeAdminSpy).toHaveBeenCalledWith("acme", "uid-bob"));
  });

  it("offers neither demotion nor removal for the only org_admin", async () => {
    mockMembers = [
      member({ user_id: "uid-me", is_org_admin: true }),
      member({ user_id: "uid-bob" }),
    ];
    renderTeamPage();

    await openMember("uid-me");
    expect(await screen.findByTestId("team-panel-toggle-admin-uid-me")).toBeDisabled();
    expect(screen.getByTestId("team-panel-remove-uid-me")).toBeDisabled();
  });

  it("removes an ordinary member", async () => {
    mockMembers = [
      member({ user_id: "uid-me", is_org_admin: true }),
      member({ user_id: "uid-bob" }),
    ];
    renderTeamPage();

    await openMember("uid-bob");
    fireEvent.click(await screen.findByTestId("team-panel-remove-uid-bob"));
    await waitFor(() => expect(removeSpy).toHaveBeenCalledWith("acme", "uid-bob"));
  });

  it("surfaces the server's refusal rather than pretending the removal happened", async () => {
    mockMembers = [
      member({ user_id: "uid-me", is_org_admin: true }),
      member({ user_id: "uid-bob" }),
    ];
    removeSpy.mockRejectedValueOnce(new Error("Cannot remove the last org_admin"));
    renderTeamPage();

    await openMember("uid-bob");
    fireEvent.click(await screen.findByTestId("team-panel-remove-uid-bob"));
    expect(await screen.findByTestId("team-error")).toHaveTextContent(
      "Cannot remove the last org_admin",
    );
  });

  it("keeps the delete button inert until the org id is retyped, then sends the confirmation", async () => {
    mockMembers = [member({ user_id: "uid-me", is_org_admin: true })];
    renderTeamPage();

    fireEvent.click(await screen.findByTestId("team-delete-org"));
    const submit = await screen.findByTestId("team-delete-submit");
    expect(submit).toBeDisabled();

    fireEvent.change(screen.getByTestId("team-delete-confirm"), {
      target: { value: "acmee" },
    });
    expect(submit).toBeDisabled();

    fireEvent.change(screen.getByTestId("team-delete-confirm"), { target: { value: "acme" } });
    await waitFor(() => expect(submit).not.toBeDisabled());
    fireEvent.click(submit);
    await waitFor(() => expect(deleteOrgSpy).toHaveBeenCalledWith("acme", "acme"));
  });

  it("offers the configuration download inside the deletion flow", async () => {
    mockMembers = [member({ user_id: "uid-me", is_org_admin: true })];
    // jsdom implements neither object URLs nor navigation-by-anchor.
    const createObjectURL = vi.fn(() => "blob:config");
    const revokeObjectURL = vi.fn();
    vi.stubGlobal("URL", { ...URL, createObjectURL, revokeObjectURL });
    renderTeamPage();

    fireEvent.click(await screen.findByTestId("team-delete-org"));
    fireEvent.click(await screen.findByTestId("team-export-config"));

    await waitFor(() => expect(exportSpy).toHaveBeenCalledWith("acme"));
    await waitFor(() => expect(createObjectURL).toHaveBeenCalled());
    expect(await screen.findByText(t("teamPage.downloadedButton"))).toBeInTheDocument();
    vi.unstubAllGlobals();
  });

  it("hides the delete-organization section on a single-tenant deploy", async () => {
    mockMultitenancy = false;
    mockMembers = [member({ user_id: "uid-me", is_org_admin: true })];
    renderTeamPage();

    await screen.findByTestId("team-page");
    expect(screen.queryByTestId("team-delete-org")).not.toBeInTheDocument();
  });
});

describe("TeamPage for a holder of user_management alone", () => {
  // REQ-1327 (amended 2026-11-14, 2026-11-16): granting, revoking and deleting are refused by the
  // server for this caller, so the page offers none of them.
  beforeEach(() => {
    mockMultitenancy = true;
    mockCapabilities = ["user_management"];
    mockMembers = [
      member({ user_id: "uid-me" }),
      member({ user_id: "uid-ann", is_org_admin: true }),
      member({ user_id: "uid-bob" }),
    ];
  });

  it("offers no promotion or demotion", async () => {
    renderTeamPage();
    await openMember("uid-bob");
    expect(await screen.findByTestId("team-panel-remove-uid-bob")).toBeInTheDocument();
    expect(screen.queryByTestId("team-panel-toggle-admin-uid-bob")).toBeNull();
    await openMember("uid-ann");
    await screen.findByTestId("member-attributes");
    expect(screen.queryByTestId("team-panel-toggle-admin-uid-ann")).toBeNull();
  });

  it("offers removal of an ordinary member but not of an org_admin", async () => {
    renderTeamPage();
    await openMember("uid-bob");
    expect(await screen.findByTestId("team-panel-remove-uid-bob")).toBeInTheDocument();
    await openMember("uid-ann");
    await screen.findByTestId("member-attributes");
    expect(screen.queryByTestId("team-panel-remove-uid-ann")).toBeNull();
  });

  it("offers no deletion of the organization", async () => {
    renderTeamPage();
    await screen.findByTestId("team-member-uid-bob");
    expect(screen.queryByTestId("team-delete-org")).toBeNull();
  });
});

describe("TeamPage for the platform", () => {
  beforeEach(() => {
    mockMultitenancy = true;
    mockCapabilities = ["cross_org", "user_management"];
    mockMembers = [
      member({ user_id: "uid-ann", is_org_admin: true }),
      member({ user_id: "uid-bob" }),
    ];
  });

  it("offers the appointment of an org admin and the org's deletion", async () => {
    renderTeamPage();
    await openMember("uid-bob");
    expect(await screen.findByTestId("team-panel-toggle-admin-uid-bob")).toBeInTheDocument();
    expect(screen.getByTestId("team-delete-org")).toBeInTheDocument();
  });
});

describe("TeamPage member attributes", () => {
  it("opens the selected member's attributes beside the list; the row holds no actions", async () => {
    mockMembers = [member({ user_id: "uid-a", email: "a@example.test" })];
    mockCapabilities = ORG_ADMIN_CAPS;
    renderTeamPage();
    const row = await screen.findByTestId("team-member-uid-a");
    // REQ-2277: the row only selects.
    expect(within(row).queryAllByRole("button")).toEqual([]);
    expect(screen.queryByTestId("team-panel-toggle-admin-uid-a")).toBeNull();
    fireEvent.click(row);
    expect(await screen.findByTestId("member-attr-org-region")).toBeInTheDocument();
    // What can be done to the member is in the panel's head.
    const actions = screen.getByTestId("team-members-split-actions");
    expect(within(actions).getByTestId("team-panel-toggle-admin-uid-a")).toBeInTheDocument();
    expect(within(actions).getByTestId("team-panel-remove-uid-a")).toBeInTheDocument();
  });
});
