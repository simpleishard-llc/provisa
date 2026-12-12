// Copyright (c) 2026 Kenneth Stott
// Canary: 6c1a94f7-0d28-4b53-9e61-af73208d5cb4
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-1487: choosing which branch of the org's model this browser reads.
//
// The switcher is the ONLY place an environment is chosen, so what is asserted here is the two
// things that make the choice hold: the name it leaves in localStorage — which is what the fetch
// interceptor and the Apollo link both read — and the cache reset that keeps the environment being
// left from surviving in Apollo's store.

import { describe, it, expect, vi, beforeEach } from "vitest";
import { render, screen, waitFor, fireEvent } from "../test-utils/render";
import { notifications } from "@mantine/notifications";
import { EnvSwitcher } from "../components/EnvSwitcher";
import { modelReplaced } from "../apolloClient";
import { ENV_STORAGE_KEY } from "../lib/authFetch";
import { ENVIRONMENTS_CHANGED_EVENT } from "../api/environments";
import type { BranchSync, Environment } from "../api/environments";

// REQ-1573: being served by an environment other than prod is a right, so the switcher reads the
// caller's capabilities as well as their org.
const auth = {
  activeOrgId: "acme" as string | null,
  capabilities: ["environment_switch"] as string[],
  // REQ-1602: rights the caller is SHOWN without holding them.
  demonstrated: [] as string[],
  loading: false,
  // REQ-1596/REQ-1617: the membership carries the environment it is confined to, and that pin is
  // what the org serves this caller — not the name this browser happens to have stored.
  orgMemberships: [] as { org_id: string; env_name?: string | null }[],
  // REQ-1528: rights are per environment, so a switch re-reads the identity.
  rebind: vi.fn().mockResolvedValue(undefined),
};
vi.mock("../context/AuthContext", () => ({ useAuth: () => auth }));
vi.mock("@mantine/notifications", () => ({ notifications: { show: vi.fn() } }));
// The store reset is the switch's other half, so what is asserted is that it happens. A real
// ApolloClient here would put a network stack behind a menu click and test that instead.
vi.mock("../apolloClient", () => ({ modelReplaced: vi.fn().mockResolvedValue(undefined) }));
vi.mock("../api/environments", () => ({
  fetchEnvironments: vi.fn(),
  fetchBranchSync: vi.fn(),
  undoEnvironment: vi.fn(),
  redoEnvironment: vi.fn(),
  ENVIRONMENTS_CHANGED_EVENT: "provisa:environments-changed",
  // REQ-2261: the stages and their colours are constants, not calls; the mock keeps them.
  ENVIRONMENT_STAGES: ["production", "preprod", "test", "development"],
  STAGE_COLOR: { production: "red", preprod: "orange", test: "blue", development: "gray" },
}));

import {
  fetchBranchSync,
  fetchEnvironments,
  redoEnvironment,
  undoEnvironment,
} from "../api/environments";
const mockFetch = vi.mocked(fetchEnvironments);
const mockSync = vi.mocked(fetchBranchSync);
const mockUndo = vi.mocked(undoEnvironment);
const mockRedo = vi.mocked(redoEnvironment);

function syncOf(overrides: Partial<BranchSync> = {}): BranchSync {
  return {
    local: "aaaaaaa",
    remote: "aaaaaaa",
    ahead: 0,
    behind: 0,
    diverged: false,
    unsynced: false,
    ...overrides,
  };
}

function env(name: string, overrides: Partial<Environment> = {}): Environment {
  return {
    name,
    stage: name === "prod" ? "production" : "development",
    created_at: null,
    created_by: null,
    expires_at: null,
    expired_kept_by: {},
    protected: false,
    drifted: false,
    parent: name === "prod" ? null : "prod",
    data_mode: name === "prod" ? null : "inherit",
    mutation_handling: "refused",
    can_undo: true,
    can_redo: false,
    deployed_sha: "aaaaaaa",
    status: "ready",
    source_count: 2,
    unbound_source_count: 0,
    ...overrides,
  };
}

const reload = vi.fn();

beforeEach(() => {
  vi.clearAllMocks();
  localStorage.clear();
  auth.activeOrgId = "acme";
  auth.capabilities = ["environment_switch"];
  auth.demonstrated = [];
  auth.loading = false;
  auth.orgMemberships = [{ org_id: "acme", env_name: null }];
  mockSync.mockResolvedValue({ remote_configured: true, branches: { prod: syncOf() } });
  Object.defineProperty(window, "location", {
    configurable: true,
    value: { ...window.location, reload },
  });
});

describe("EnvSwitcher", () => {
  it("marks an environment that is present and inert, and no other", async () => {
    // REQ-2299: its model is there and none of its sources is bound.
    mockFetch.mockResolvedValue([
      env("prod"),
      env("dev", { status: "inert", unbound_source_count: 2 }),
      env("empty", { status: "absent", source_count: 0 }),
    ]);
    render(<EnvSwitcher />);
    fireEvent.click(await screen.findByTestId("env-switcher-trigger"));
    expect(await screen.findByTestId("env-status-dev")).toHaveTextContent("Inert");
    expect(screen.queryByTestId("env-status-prod")).toBeNull();
    expect(screen.queryByTestId("env-status-empty")).toBeNull();
  });

  it("shows the stage beside each environment's name, and beside the one being read", async () => {
    // REQ-2261: a label only -- what the caller may do is unchanged by it.
    mockFetch.mockResolvedValue([env("prod"), env("eu", { stage: "production" }), env("dev")]);
    render(<EnvSwitcher />);
    const trigger = await screen.findByTestId("env-switcher-stage");
    expect(trigger).toHaveAttribute("data-stage", "production");
    expect(trigger).toHaveTextContent("Production");
    fireEvent.click(screen.getByTestId("env-switcher-trigger"));
    expect(await screen.findByTestId("env-stage-dev")).toHaveTextContent("Development");
    expect(screen.getByTestId("env-stage-eu")).toHaveTextContent("Production");
    expect(screen.getByTestId("env-stage-prod")).toHaveAttribute("data-stage", "production");
  });

  it("names the environment being read, which is prod when none is selected", async () => {
    mockFetch.mockResolvedValue([env("prod"), env("dev")]);
    render(<EnvSwitcher />);
    expect(await screen.findByTestId("env-switcher-trigger")).toHaveTextContent("Env: prod");
  });

  it("writes the chosen name where both clients read it", async () => {
    mockFetch.mockResolvedValue([env("prod"), env("dev")]);
    render(<EnvSwitcher />);
    fireEvent.click(await screen.findByTestId("env-switcher-trigger"));
    fireEvent.click(await screen.findByText("dev"));
    await waitFor(() => expect(localStorage.getItem(ENV_STORAGE_KEY)).toBe("dev"));
  });

  it("resets the store, so no other environment's model survives the switch", async () => {
    // And WITHOUT reloading the page: the reload threw the whole application away and put the
    // loading splash back on screen in the middle of a two-click gesture.
    mockFetch.mockResolvedValue([env("prod"), env("dev")]);
    render(<EnvSwitcher />);
    fireEvent.click(await screen.findByTestId("env-switcher-trigger"));
    fireEvent.click(await screen.findByText("dev"));
    await waitFor(() => expect(modelReplaced).toHaveBeenCalled());
    expect(reload).not.toHaveBeenCalled();
  });

  it("clears the key for prod rather than sending its name", async () => {
    // A request naming no environment is served prod, so selecting prod is clearing the selection.
    localStorage.setItem(ENV_STORAGE_KEY, "dev");
    mockFetch.mockResolvedValue([env("prod"), env("dev")]);
    render(<EnvSwitcher />);
    fireEvent.click(await screen.findByTestId("env-switcher-trigger"));
    fireEvent.click(await screen.findByText("prod"));
    await waitFor(() => expect(localStorage.getItem(ENV_STORAGE_KEY)).toBeNull());
  });

  it("drops a selection the org no longer has", async () => {
    // An unknown environment is answered 404 by design and never falls back to prod, so a name the
    // list does not carry would make every request fail until it was cleared by hand.
    localStorage.setItem(ENV_STORAGE_KEY, "deleted-branch");
    mockFetch.mockResolvedValue([env("prod")]);
    render(<EnvSwitcher />);
    await waitFor(() => expect(localStorage.getItem(ENV_STORAGE_KEY)).toBeNull());
    expect(reload).toHaveBeenCalled();
  });

  it("re-reads the list when a branch is created elsewhere", async () => {
    // The admin page that creates a branch is a different tree; without the announcement this menu
    // keeps showing the list it read at mount and the new branch cannot be selected at all.
    mockFetch.mockResolvedValue([env("prod")]);
    render(<EnvSwitcher />);
    await screen.findByTestId("env-switcher-trigger");
    mockFetch.mockResolvedValue([env("prod"), env("dev")]);
    fireEvent(window, new Event(ENVIRONMENTS_CHANGED_EVENT));
    fireEvent.click(await screen.findByTestId("env-switcher-trigger"));
    expect(await screen.findByText("dev")).toBeInTheDocument();
  });

  it("is a menu even when the org has one environment", async () => {
    mockFetch.mockResolvedValue([env("prod")]);
    render(<EnvSwitcher />);
    const trigger = await screen.findByTestId("env-switcher-trigger");
    expect(trigger).toHaveTextContent("Env: prod");
    fireEvent.click(trigger);
    expect(await screen.findByText("prod")).toBeInTheDocument();
  });

  // REQ-1552: what the branch being worked in owes the remote, said where the work happens.
  it("says how far the environment being read is from the remote", async () => {
    mockFetch.mockResolvedValue([env("prod")]);
    mockSync.mockResolvedValue({
      remote_configured: true,
      branches: { prod: syncOf({ ahead: 2, behind: 0 }) },
    });
    render(<EnvSwitcher />);
    const badge = await screen.findByTestId("env-switcher-state");
    expect(badge).toHaveAttribute("data-state", "ahead");
    expect(badge).toHaveTextContent("2 to push");
  });

  it("says nothing when the branch owes the remote nothing", async () => {
    // A badge shown in every state is a badge that says nothing in the state that matters.
    mockFetch.mockResolvedValue([env("prod")]);
    render(<EnvSwitcher />);
    await screen.findByTestId("env-switcher-trigger");
    await waitFor(() => expect(mockSync).toHaveBeenCalled());
    expect(screen.queryByTestId("env-switcher-state")).toBeNull();
  });

  it("leaves whether the org mirrors anywhere to the environments page", async () => {
    // That is a property of the org, not of the branch being worked in, and this switcher is on
    // every screen -- it says what this environment owes, and nothing about the org's setup.
    mockFetch.mockResolvedValue([env("prod")]);
    mockSync.mockResolvedValue({ remote_configured: false, branches: {} });
    render(<EnvSwitcher />);
    await screen.findByTestId("env-switcher-trigger");
    await waitFor(() => expect(mockSync).toHaveBeenCalled());
    expect(screen.queryByTestId("env-switcher-state")).toBeNull();
    fireEvent.click(screen.getByTestId("env-switcher-trigger"));
    expect(await screen.findByTestId("env-switcher-undo")).toBeInTheDocument();
    expect(screen.queryByTestId("env-switcher-no-remote")).toBeNull();
  });

  // REQ-1543: the change was made in this environment, so the way back is offered beside its name.
  it("steps the environment being read back along its own history", async () => {
    localStorage.setItem(ENV_STORAGE_KEY, "dev");
    mockFetch.mockResolvedValue([env("prod"), env("dev")]);
    mockUndo.mockResolvedValue({
      report: { added: 0, changed: 0, removed: 0 },
      deployed_sha: "bbbbbbbcccc",
      redo_sha: "aaaaaaa",
      refreshed: true,
    });
    render(<EnvSwitcher />);
    fireEvent.click(await screen.findByTestId("env-switcher-trigger"));
    fireEvent.click(await screen.findByTestId("env-switcher-undo"));
    await waitFor(() => expect(mockUndo).toHaveBeenCalledWith("acme", "dev"));
    await waitFor(() => expect(modelReplaced).toHaveBeenCalled());
    expect(reload).not.toHaveBeenCalled();
  });

  // REQ-1553: neither end of the line is offered into a refusal.
  // REQ-1504: a step into a protected environment is proposed; nothing was applied, so the model
  // on screen is not replaced.
  it("says a step into a protected environment is proposed and replaces nothing", async () => {
    mockFetch.mockResolvedValue([env("prod")]);
    vi.mocked(modelReplaced).mockClear();
    mockUndo.mockResolvedValue({
      request: { id: 7, source_sha: "bbbbbbbcccc", target_env: "prod" } as never,
      applied: false,
      requires_approval: true,
    });
    render(<EnvSwitcher />);
    fireEvent.click(await screen.findByTestId("env-switcher-trigger"));
    fireEvent.click(await screen.findByTestId("env-switcher-undo"));
    await waitFor(() =>
      expect(notifications.show).toHaveBeenCalledWith(
        expect.objectContaining({
          message: expect.stringContaining("bbbbbbb is proposed for prod"),
        }),
      ),
    );
    expect(modelReplaced).not.toHaveBeenCalled();
  });

  it("withholds undo at the first commit and redo when nothing was stepped back from", async () => {
    mockFetch.mockResolvedValue([env("prod", { can_undo: false, can_redo: false })]);
    render(<EnvSwitcher />);
    fireEvent.click(await screen.findByTestId("env-switcher-trigger"));
    expect(await screen.findByTestId("env-switcher-undo")).toHaveAttribute("data-disabled", "true");
    expect(screen.getByTestId("env-switcher-redo")).toHaveAttribute("data-disabled", "true");
    fireEvent.click(screen.getByTestId("env-switcher-undo"));
    expect(mockUndo).not.toHaveBeenCalled();
  });

  // REQ-1553: editing the model moves the cursor server-side and tells this menu nothing, so what
  // was true at mount is not what to show when the menu is opened.
  it("re-reads the row when the menu opens, so a change made since mount lights undo", async () => {
    mockFetch.mockResolvedValueOnce([env("prod", { can_undo: false })]);
    render(<EnvSwitcher />);
    const trigger = await screen.findByTestId("env-switcher-trigger");
    await waitFor(() => expect(mockFetch).toHaveBeenCalledTimes(1));
    mockFetch.mockResolvedValue([env("prod", { can_undo: true })]);
    fireEvent.click(trigger);
    await waitFor(() =>
      expect(screen.getByTestId("env-switcher-undo")).not.toHaveAttribute("data-disabled"),
    );
  });

  it("offers redo once the environment has stepped back from something", async () => {
    mockFetch.mockResolvedValue([env("prod", { can_redo: true })]);
    mockRedo.mockResolvedValue({
      report: { added: 0, changed: 0, removed: 0 },
      deployed_sha: "cccccccdddd",
      redo_sha: null,
      refreshed: true,
    });
    render(<EnvSwitcher />);
    fireEvent.click(await screen.findByTestId("env-switcher-trigger"));
    fireEvent.click(await screen.findByTestId("env-switcher-redo"));
    await waitFor(() => expect(mockRedo).toHaveBeenCalledWith("acme", "prod"));
  });

  it("renders nothing before an org is chosen", () => {
    auth.activeOrgId = null;
    render(<EnvSwitcher />);
    expect(screen.queryByTestId("env-switcher-trigger")).toBeNull();
    expect(mockFetch).not.toHaveBeenCalled();
  });

  // REQ-1573: switching environments is org_admin's and developer's; an analyst works in prod.
  it("is not shown to a caller who may not be served another environment", async () => {
    auth.capabilities = ["usage", "query_development"];
    mockFetch.mockResolvedValue([env("prod"), env("dev")]);
    render(<EnvSwitcher />);
    await waitFor(() => expect(mockFetch).not.toHaveBeenCalled());
    expect(screen.queryByTestId("env-switcher-trigger")).toBeNull();
  });

  // A role shown this right without holding it (the sandbox) never had a real environment to move
  // to, so no control is rendered at all -- not even an illustrative stub (a sandbox visitor is
  // always served their own ephemeral environment, never prod, and a dropdown claiming otherwise
  // would misrepresent that).
  it("renders nothing for a role that is only shown the right, not holding it", async () => {
    auth.capabilities = ["usage"];
    auth.demonstrated = ["environment_switch"];
    mockFetch.mockResolvedValue([env("prod"), env("dev")]);
    render(<EnvSwitcher />);
    await waitFor(() => expect(mockFetch).not.toHaveBeenCalled());
    expect(screen.queryByTestId("env-switcher-trigger")).not.toBeInTheDocument();
  });

  it.each([[["platform_settings", "cross_org"]], [["admin"]], [["superadmin"]]])(
    "is not shown to a caller holding %s: nothing stands in for the right",
    async (held) => {
      // REQ-1327: being served by another environment is the org's data plane.
      auth.capabilities = held;
      mockFetch.mockResolvedValue([env("prod"), env("dev")]);
      render(<EnvSwitcher />);
      await waitFor(() => expect(mockFetch).not.toHaveBeenCalled());
      expect(screen.queryByTestId("env-switcher-trigger")).not.toBeInTheDocument();
    },
  );

  it("drops a selection made before the right was withdrawn", async () => {
    // Every request would otherwise keep carrying the name, and the server answers each one 403.
    localStorage.setItem(ENV_STORAGE_KEY, "dev");
    auth.capabilities = ["usage"];
    mockFetch.mockResolvedValue([env("prod"), env("dev")]);
    render(<EnvSwitcher />);
    await waitFor(() => expect(localStorage.getItem(ENV_STORAGE_KEY)).toBeNull());
    expect(reload).toHaveBeenCalled();
  });

  // REQ-1617: a membership pinned to one environment (the per-visitor ephemeral an invitation
  // seats) is served from that environment whatever this browser names, so the pin is what this
  // control reports and the only row it offers — a sandbox visitor was reading their ephemeral
  // branch under a header that said prod.
  it("names the pinned environment, not prod, for a confined membership", async () => {
    auth.orgMemberships = [{ org_id: "acme", env_name: "ephemeral_a3446a2c" }];
    mockFetch.mockResolvedValue([
      env("prod"),
      env("ephemeral_a3446a2c"),
      env("ephemeral_0c57a70a"),
    ]);
    render(<EnvSwitcher />);
    expect(await screen.findByTestId("env-switcher-trigger")).toHaveTextContent(
      "Env: ephemeral_a3446a2c",
    );
  });

  it("offers a confined membership nothing but its own environment", async () => {
    // The rest of the org's list is other visitors' branches: naming them tells one visitor about
    // another's, and choosing one is refused server-side with `env.switch_forbidden`.
    auth.orgMemberships = [{ org_id: "acme", env_name: "ephemeral_a3446a2c" }];
    mockFetch.mockResolvedValue([
      env("prod"),
      env("ephemeral_a3446a2c"),
      env("ephemeral_0c57a70a"),
    ]);
    render(<EnvSwitcher />);
    fireEvent.click(await screen.findByTestId("env-switcher-trigger"));
    expect(await screen.findByText("ephemeral_a3446a2c")).toBeInTheDocument();
    expect(screen.queryByText("ephemeral_0c57a70a")).not.toBeInTheDocument();
    expect(screen.queryByText("prod")).not.toBeInTheDocument();
  });

  it("drops a stored name the pin has taken over from", async () => {
    // Every request naming an environment other than the pin — prod included — is answered 403,
    // so a name stored before the membership was confined has to go.
    localStorage.setItem(ENV_STORAGE_KEY, "dev");
    auth.orgMemberships = [{ org_id: "acme", env_name: "ephemeral_a3446a2c" }];
    mockFetch.mockResolvedValue([env("prod"), env("ephemeral_a3446a2c")]);
    render(<EnvSwitcher />);
    await waitFor(() => expect(localStorage.getItem(ENV_STORAGE_KEY)).toBeNull());
    expect(reload).toHaveBeenCalled();
  });

  it("leaves an unconfined membership choosing for itself", async () => {
    localStorage.setItem(ENV_STORAGE_KEY, "dev");
    mockFetch.mockResolvedValue([env("prod"), env("dev")]);
    render(<EnvSwitcher />);
    expect(await screen.findByTestId("env-switcher-trigger")).toHaveTextContent("Env: dev");
    expect(localStorage.getItem(ENV_STORAGE_KEY)).toBe("dev");
    expect(reload).not.toHaveBeenCalled();
  });

  it("keeps the selection while the bootstrap is still in flight", async () => {
    // A caller carries no capabilities until /auth/me answers, and reading that as a withdrawal
    // would clear a legitimate selection and reload the page on every cold start.
    localStorage.setItem(ENV_STORAGE_KEY, "dev");
    auth.capabilities = [];
    auth.loading = true;
    mockFetch.mockResolvedValue([env("prod"), env("dev")]);
    render(<EnvSwitcher />);
    await waitFor(() => expect(mockFetch).not.toHaveBeenCalled());
    expect(localStorage.getItem(ENV_STORAGE_KEY)).toBe("dev");
    expect(reload).not.toHaveBeenCalled();
  });
});
