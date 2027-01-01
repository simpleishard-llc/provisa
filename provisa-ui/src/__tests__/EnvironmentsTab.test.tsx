// Copyright (c) 2026 Kenneth Stott
// Canary: 0e5c3947-b18d-42fa-9a76-2c81f0d64b73
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-1487..REQ-1529: the environments page, and the rules it is expected not to let a person walk
// into — prod cannot be deleted, a merge into a protected environment is a proposal rather than an
// application, and a preview is a separate act from the merge it describes.

import { describe, it, expect, vi, beforeEach } from "vitest";
import { render, screen, waitFor, fireEvent, within } from "../test-utils/render";
import { EnvironmentsTab } from "../components/admin/EnvironmentsTab";
import type { BranchSync, Environment } from "../api/environments";
import { expectFilterFindsEveryCell } from "../test-utils/listFilter";
import { notifications } from "@mantine/notifications";

// The notification host is not mounted in these renders, so what a notification SAYS is read off
// the call rather than out of the DOM (REQ-1556).
vi.mock("@mantine/notifications", () => ({ notifications: { show: vi.fn() } }));

const auth = {
  activeOrgId: "acme" as string | null,
  capabilities: ["environment_management"],
  userId: "me" as string | null,
};
vi.mock("../context/AuthContext", () => ({ useAuth: () => auth }));
vi.mock("../api/environments", () => ({
  // isBase is a pure derivation over a row, not a call — the component reads it the way it reads
  // any other field, so the mock keeps the real one.
  isBase: (e: { data_mode: string | null }) => e.data_mode !== "inherit",
  // REQ-2261: the stages and their colours are constants, not calls; the mock keeps them.
  ENVIRONMENT_STAGES: ["production", "preprod", "test", "development"],
  STAGE_COLOR: { production: "red", preprod: "orange", test: "blue", development: "gray" },
  // The refusal's error class, as the tab tells it apart by `instanceof` (REQ-1918).
  EnvironmentInUse: class EnvironmentInUse extends Error {
    dependents: unknown[];
    constructor(message: string, dependents: unknown[]) {
      super(message);
      this.dependents = dependents;
    }
  },
  fetchEnvironments: vi.fn(),
  createEnvironment: vi.fn(),
  deleteEnvironment: vi.fn(),
  patchEnvironment: vi.fn(),
  previewMerge: vi.fn(),
  mergeEnvironment: vi.fn(),
  requestReview: vi.fn(),
  fetchBranchSync: vi.fn(),
  pushEnvironment: vi.fn(),
  rebuildEnvironment: vi.fn(),
  pullEnvironment: vi.fn(),
  // REQ-1556: the refusal is recognised by TYPE rather than by parsing its message, so the mock
  // has to hand back a real class for the component's instanceof to mean anything.
  DivergedError: class DivergedError extends Error {
    base: string | null;
    conflicts: unknown[];

    constructor(message: string, base: string | null, conflicts: unknown[]) {
      super(message);
      this.base = base;
      this.conflicts = conflicts;
      this.name = "DivergedError";
    }
  },
  fetchMergeRequests: vi.fn(),
  decideMergeRequest: vi.fn(),
  fetchRepoIntegration: vi.fn(),
  saveRepoIntegration: vi.fn(),
  fetchRepoBranches: vi.fn(),
  listRemoteBranches: vi.fn(),
  fetchRemoteBranches: vi.fn(),
  fetchRepoHistory: vi.fn(),
  fetchRepoFiles: vi.fn(),
  fetchRepoFile: vi.fn(),
}));

import {
  createEnvironment,
  deleteEnvironment,
  EnvironmentInUse,
  fetchEnvironments,
  fetchMergeRequests,
  fetchRemoteBranches,
  fetchRepoBranches,
  fetchRepoFile,
  fetchRepoFiles,
  fetchRepoHistory,
  listRemoteBranches,
  fetchRepoIntegration,
  mergeEnvironment,
  patchEnvironment,
  previewMerge,
  requestReview,
  fetchBranchSync,
  pushEnvironment,
  rebuildEnvironment,
  pullEnvironment,
  DivergedError,
} from "../api/environments";

const mockList = vi.mocked(fetchEnvironments);
const mockCreate = vi.mocked(createEnvironment);
const mockDelete = vi.mocked(deleteEnvironment);
const mockMerge = vi.mocked(mergeEnvironment);
const mockPreview = vi.mocked(previewMerge);
const mockRebuild = vi.mocked(rebuildEnvironment);
const mockReview = vi.mocked(requestReview);
const mockSync = vi.mocked(fetchBranchSync);
const mockPush = vi.mocked(pushEnvironment);
const mockPull = vi.mocked(pullEnvironment);

/** A branch's standing against the remote, defaulting to the two lines agreeing. */
function syncOf(overrides: Partial<BranchSync> = {}): BranchSync {
  return {
    local: "abc1234",
    remote: "abc1234",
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
    created_by: "someone",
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

beforeEach(() => {
  localStorage.clear();
  vi.clearAllMocks();
  auth.activeOrgId = "acme";
  auth.capabilities = ["environment_management"];
  mockList.mockResolvedValue([env("prod", { protected: true }), env("dev")]);
  // Mantine keeps every tab panel mounted, so the three sibling panels load with this one.
  vi.mocked(fetchMergeRequests).mockResolvedValue([]);
  vi.mocked(fetchRepoIntegration).mockResolvedValue({
    remote: null,
    status_webhook: null,
    configured: false,
  });
  vi.mocked(fetchRepoBranches).mockResolvedValue([]);
  vi.mocked(listRemoteBranches).mockResolvedValue({});
  vi.mocked(fetchRemoteBranches).mockResolvedValue({});
  vi.mocked(fetchRepoHistory).mockResolvedValue([]);
  vi.mocked(fetchRepoFiles).mockResolvedValue([]);
  vi.mocked(fetchRepoFile).mockResolvedValue("");
  mockSync.mockResolvedValue({
    remote_configured: true,
    branches: { prod: syncOf(), dev: syncOf() },
  });
});

/** REQ-2277: open an environment's panel from its row; its actions are in the panel's head. */
async function openEnv(name: string) {
  fireEvent.click(await screen.findByTestId(`env-row-${name}`));
  await screen.findByTestId(`env-read-${name}`);
}

describe("EnvironmentsTab filter", () => {
  it("finds each environment by every text its row shows", async () => {
    mockList.mockResolvedValue([
      env("prod", { protected: true, expires_at: "2027-01-01" }),
      env("dev", { drifted: true, created_by: "ada", expired_kept_by: { view: 1 } }),
    ]);
    mockSync.mockResolvedValue({
      remote_configured: true,
      branches: { prod: syncOf(), dev: syncOf({ ahead: 2 }) },
    });
    render(<EnvironmentsTab title="Admin — Environments" />);
    await screen.findByTestId("env-sync-dev");
    await expectFilterFindsEveryCell(screen.getByTestId("environments-filter"), () =>
      screen.getByTestId("environments-list"),
    );
  });

  it("says nothing matches when the filter empties the list", async () => {
    render(<EnvironmentsTab title="Admin — Environments" />);
    await screen.findByTestId("env-row-dev");
    fireEvent.change(screen.getByTestId("environments-filter"), {
      target: { value: "no-such-environment" },
    });
    expect(screen.getByTestId("environments-empty")).toHaveTextContent(
      "No environments match the filter.",
    );
  });
});

describe("EnvironmentsTab", () => {
  it("opens an environment's panel from its row, by its deep link", async () => {
    render(<EnvironmentsTab title="Admin — Environments" />);
    fireEvent.click(await screen.findByTestId("env-row-dev"));
    expect(await screen.findByTestId("env-read-dev")).toBeInTheDocument();
    fireEvent.click(screen.getByTestId("env-row-dev"));
    expect(screen.queryByTestId("env-read-dev")).toBeNull();
  });

  it("keeps the row to selecting, and puts the environment's actions in its panel's head", async () => {
    // REQ-2277: rows only select, as on every other object management page.
    mockList.mockResolvedValue([env("prod"), env("dev", { drifted: true })]);
    render(<EnvironmentsTab title="Admin — Environments" />);
    const row = await screen.findByTestId("env-row-dev");
    expect(within(row).queryAllByRole("button")).toEqual([]);
    expect(within(row).queryAllByRole("switch")).toEqual([]);
    expect(within(row).queryAllByRole("textbox")).toEqual([]);
    await openEnv("dev");
    const head = screen.getByTestId("environments-split-actions");
    for (const action of ["stage", "protected", "rebuild", "merge", "push", "pull", "delete"]) {
      expect(within(head).getByTestId(`env-panel-${action}-dev`)).toBeInTheDocument();
    }
  });

  it("protects an environment from its panel", async () => {
    vi.mocked(patchEnvironment).mockResolvedValue(env("dev", { protected: true }));
    render(<EnvironmentsTab title="Admin — Environments" />);
    await openEnv("dev");
    fireEvent.click(await screen.findByTestId("env-panel-protected-dev"));
    await waitFor(() =>
      expect(patchEnvironment).toHaveBeenCalledWith("acme", "dev", { protected: true }),
    );
  });

  it("tells present and inert from absent and from ready, on the row and in the panel", async () => {
    // REQ-2299
    mockList.mockResolvedValue([
      env("prod"),
      env("partly", { unbound_source_count: 1 }),
      env("dev", { status: "inert", unbound_source_count: 2 }),
      env("empty", { status: "absent", source_count: 0 }),
    ]);
    render(<EnvironmentsTab title="Admin — Environments" />);
    expect(await screen.findByTestId("env-status-dev")).toHaveTextContent(/^Inert$/);
    expect(screen.getByTestId("env-status-prod")).toHaveTextContent(/^Ready$/);
    expect(screen.getByTestId("env-status-partly")).toHaveTextContent(/^Ready, 1 unbound$/);
    expect(screen.getByTestId("env-status-empty")).toHaveTextContent(/^No sources$/);
    fireEvent.click(screen.getByTestId("env-row-dev"));
    expect(await screen.findByTestId("env-read-dev")).toHaveTextContent("Inert");
  });

  it("changes an environment's stage from its panel", async () => {
    // REQ-2261: an environment-management act, sent as the stage alone.
    vi.mocked(patchEnvironment).mockResolvedValue(env("dev", { stage: "preprod" }));
    render(<EnvironmentsTab title="Admin — Environments" />);
    await openEnv("dev");
    const stage = await screen.findByTestId("env-panel-stage-dev");
    expect(stage).toHaveTextContent("Development");
    fireEvent.click(stage);
    fireEvent.click(await screen.findByTestId("env-panel-stage-dev-preprod"));
    await waitFor(() =>
      expect(patchEnvironment).toHaveBeenCalledWith("acme", "dev", { stage: "preprod" }),
    );
  });

  it("lets an environment's owner change its stage, and no one else without the org right", async () => {
    // REQ-2155: environment_owned_management manages the environments the holder created.
    auth.capabilities = ["environment_owned_management"];
    mockList.mockResolvedValue([env("prod"), env("mine", { created_by: "me" }), env("dev")]);
    render(<EnvironmentsTab title="Admin — Environments" />);
    await openEnv("mine");
    expect(await screen.findByTestId("env-panel-stage-mine")).not.toBeDisabled();
    await openEnv("dev");
    expect(await screen.findByTestId("env-panel-stage-dev")).toBeDisabled();
    await openEnv("prod");
    expect(await screen.findByTestId("env-panel-stage-prod")).toBeDisabled();
  });

  it("offers the org's environment controls on environment_management, as its API asks", async () => {
    // REQ-1573, REQ-1327: _guard asks environment_management; org_settings opens none of these.
    render(<EnvironmentsTab title="Admin — Environments" />);
    await openEnv("dev");
    expect(await screen.findByTestId("env-panel-delete-dev")).toBeInTheDocument();
  });

  it("offers none of them on org_settings alone", async () => {
    auth.capabilities = ["org_settings"];
    render(<EnvironmentsTab title="Admin — Environments" />);
    await openEnv("dev");
    expect(await screen.findByTestId("env-panel-merge-dev")).toBeInTheDocument();
    expect(screen.queryByTestId("env-panel-delete-dev")).toBeNull();
  });

  it("withholds delete from prod, which the server refuses", async () => {
    render(<EnvironmentsTab title="Admin — Environments" />);
    await openEnv("dev");
    expect(await screen.findByTestId("env-panel-delete-dev")).toBeInTheDocument();
    await openEnv("prod");
    await screen.findByTestId("env-panel-merge-prod");
    expect(screen.queryByTestId("env-panel-delete-prod")).toBeNull();
  });

  it("deletes an environment and leaves its branch unless the branch is named too", async () => {
    // REQ-1524/REQ-1550: the ref is the record of what the environment held, so it survives by
    // default — and the remote copy is not offered until the local branch is going with it.
    mockDelete.mockResolvedValue();
    render(<EnvironmentsTab title="Admin — Environments" />);
    await openEnv("dev");
    fireEvent.click(await screen.findByTestId("env-panel-delete-dev"));
    expect(await screen.findByTestId("env-delete-branch")).not.toBeChecked();
    expect(screen.queryByTestId("env-delete-remote-branch")).toBeNull();
    fireEvent.click(screen.getByTestId("env-delete-run"));
    await waitFor(() =>
      expect(mockDelete).toHaveBeenCalledWith("acme", "dev", {
        deleteBranch: false,
        deleteRemoteBranch: false,
      }),
    );
  });

  it("shows what still refers to an environment whose delete was refused", async () => {
    // REQ-1918: nothing was removed; each thing that blocks it is listed under its kind.
    mockDelete.mockRejectedValue(
      new EnvironmentInUse("dev is still referred to by 2 item(s).", [
        {
          kind: "membership",
          id: "viv",
          name: "viv",
          label: "viv",
          via: ["user_org_memberships.env_name"],
        },
        {
          kind: "environment",
          id: "feature-x",
          name: "feature-x",
          label: "feature-x",
          via: ["environments.parent"],
        },
      ]),
    );
    render(<EnvironmentsTab title="Admin — Environments" />);
    await openEnv("dev");
    fireEvent.click(await screen.findByTestId("env-panel-delete-dev"));
    fireEvent.click(await screen.findByTestId("env-delete-run"));

    expect(await screen.findByText("Cannot delete dev yet")).toBeInTheDocument();
    expect(screen.getByTestId("dependents-membership")).toHaveTextContent("Members bound to it");
    expect(screen.getByTestId("dependents-membership")).toHaveTextContent("viv");
    expect(screen.getByTestId("dependents-environment")).toHaveTextContent("feature-x");
  });

  it("marks an expired environment that is kept, and says what keeps it", async () => {
    // REQ-1918: the expiry sweep leaves an environment something still refers to. The row says
    // so, so nobody has to read the server's log to learn it.
    mockList.mockResolvedValue([
      env("prod"),
      env("portal", {
        expires_at: "2026-01-01T00:00:00Z",
        expired_kept_by: { membership: 2, invitation: 1 },
      }),
      env("dev", { expires_at: "2099-01-01T00:00:00Z" }),
    ]);
    render(<EnvironmentsTab title="Admin — Environments" />);

    expect(await screen.findByTestId("env-expired-kept-portal")).toHaveTextContent("expired, kept");
    expect(screen.queryByTestId("env-expired-kept-dev")).toBeNull();
    expect(screen.queryByTestId("env-expired-kept-prod")).toBeNull();
  });

  it("deletes the remote branch only alongside the local one", async () => {
    mockDelete.mockResolvedValue();
    render(<EnvironmentsTab title="Admin — Environments" />);
    await openEnv("dev");
    fireEvent.click(await screen.findByTestId("env-panel-delete-dev"));
    fireEvent.click(await screen.findByTestId("env-delete-branch"));
    fireEvent.click(await screen.findByTestId("env-delete-remote-branch"));
    fireEvent.click(screen.getByTestId("env-delete-run"));
    await waitFor(() =>
      expect(mockDelete).toHaveBeenCalledWith("acme", "dev", {
        deleteBranch: true,
        deleteRemoteBranch: true,
      }),
    );
  });

  it("says which branches hold work the remote does not", async () => {
    // REQ-1546: the counts are what a person acts on, and a branch the remote has never seen is
    // named outright rather than drawn as "0 to push".
    mockSync.mockResolvedValue({
      remote_configured: true,
      branches: {
        prod: syncOf(),
        dev: syncOf({ remote: null, ahead: null, behind: null, unsynced: true }),
      },
    });
    render(<EnvironmentsTab title="Admin — Environments" />);
    expect(await screen.findByTestId("env-sync-prod")).toHaveTextContent("In sync");
    expect(screen.getByTestId("env-sync-dev")).toHaveTextContent("Not on the remote");
  });

  it("counts a branch ahead of the remote and one behind it", async () => {
    mockSync.mockResolvedValue({
      remote_configured: true,
      branches: {
        prod: syncOf({ ahead: 0, behind: 3, unsynced: true }),
        dev: syncOf({ ahead: 2, behind: 0, unsynced: true }),
      },
    });
    render(<EnvironmentsTab title="Admin — Environments" />);
    expect(await screen.findByTestId("env-sync-dev")).toHaveTextContent("2 to push");
    expect(screen.getByTestId("env-sync-prod")).toHaveTextContent("3 to pull");
  });

  it("says so when the organization has no remote at all", async () => {
    // REQ-1552: "in sync" and "mirrored nowhere" look identical from the counts alone, so the
    // absence of a remote is stated rather than left to be inferred from empty badges.
    mockSync.mockResolvedValue({ remote_configured: false, branches: {} });
    render(<EnvironmentsTab title="Admin — Environments" />);
    expect(await screen.findByTestId("env-no-remote")).toHaveTextContent("no git remote");
    expect(screen.queryByTestId("env-sync-dev")).toBeNull();
  });

  it("keeps the explanations folded away until they are asked for", async () => {
    // REQ-1552: the prose is read once and the page is a working surface; what stays visible when
    // it is folded is the one line that is not prose -- that nothing is mirrored anywhere.
    mockSync.mockResolvedValue({ remote_configured: false, branches: {} });
    render(<EnvironmentsTab title="Admin — Environments" />);
    expect(await screen.findByTestId("env-no-remote")).toBeInTheDocument();
    expect(screen.getByTestId("env-no-remote-detail")).not.toBeVisible();
    fireEvent.click(screen.getByText("About environments"));
    expect(await screen.findByTestId("env-no-remote-detail")).toBeInTheDocument();
  });

  it("marks a diverged branch rather than counting it", async () => {
    mockSync.mockResolvedValue({
      remote_configured: true,
      branches: {
        prod: syncOf(),
        dev: syncOf({ ahead: null, behind: null, diverged: true, unsynced: true }),
      },
    });
    render(<EnvironmentsTab title="Admin — Environments" />);
    expect(await screen.findByTestId("env-sync-dev")).toHaveTextContent("Diverged");
  });

  it("pushes a branch the best-effort mirror could not send", async () => {
    // REQ-1546: the mirror after a commit does not fail the edit it could not send, so this is
    // the repair a person reaches for once the badge says the remote is behind.
    mockPush.mockResolvedValue({ pushed: "abc1234", sync: syncOf() });
    render(<EnvironmentsTab title="Admin — Environments" />);
    await openEnv("dev");
    fireEvent.click(await screen.findByTestId("env-panel-push-dev"));
    await waitFor(() => expect(mockPush).toHaveBeenCalledWith("acme", "dev"));
  });

  it("says a pull found nothing rather than reporting a change", async () => {
    // REQ-1547: a pull that took nothing is not a deploy, and the message does not claim one.
    mockPull.mockResolvedValue({ applied: false, sync: syncOf() });
    render(<EnvironmentsTab title="Admin — Environments" />);
    await openEnv("dev");
    fireEvent.click(await screen.findByTestId("env-panel-pull-dev"));
    await waitFor(() => expect(mockPull).toHaveBeenCalledWith("acme", "dev"));
  });

  it("offers the repair where the drift is shown", async () => {
    // REQ-1524: an operator shown the drifted badge has the act that clears it beside it.
    mockList.mockResolvedValue([env("prod"), env("dev", { drifted: true })]);
    mockRebuild.mockResolvedValue({ sha: "abc1234", drifted: false });
    render(<EnvironmentsTab title="Admin — Environments" />);
    await openEnv("dev");
    fireEvent.click(await screen.findByTestId("env-panel-rebuild-dev"));
    await waitFor(() => expect(mockRebuild).toHaveBeenCalledWith("acme", "dev"));
    await openEnv("prod");
    await screen.findByTestId("env-panel-merge-prod");
    expect(screen.queryByTestId("env-panel-rebuild-prod")).toBeNull();
  });

  it("says a pull into a protected environment is proposed", async () => {
    // REQ-1504: nothing was applied, and the message does not claim a pull happened.
    mockPull.mockResolvedValue({
      applied: false,
      requires_approval: true,
      request: { id: 7, source_sha: "abc1234", target_env: "dev" } as never,
      sync: syncOf(),
    });
    render(<EnvironmentsTab title="Admin — Environments" />);
    await openEnv("dev");
    fireEvent.click(await screen.findByTestId("env-panel-pull-dev"));
    await waitFor(() =>
      expect(notifications.show).toHaveBeenCalledWith(
        expect.objectContaining({ message: "Proposed a deploy into dev for approval." }),
      ),
    );
  });

  it("names the objects a pull carried away from this environment", async () => {
    // REQ-1556: a fast-forward is not refused and looks like any other pull, and it can still
    // overwrite an edit sitting in this schema that no commit holds.
    mockPull.mockResolvedValue({
      applied: true,
      report: {
        added: 0,
        changed: 1,
        removed: 0,
        base: "abc1234",
        compared: true,
        conflicts: [{ path: "sales/domain.yaml", source: "changed", target: "changed" }],
      },
      sync: syncOf(),
    });
    render(<EnvironmentsTab title="Admin — Environments" />);
    await openEnv("dev");
    fireEvent.click(await screen.findByTestId("env-panel-pull-dev"));
    await waitFor(() => expect(notifications.show).toHaveBeenCalled());
    const said = vi.mocked(notifications.show).mock.calls.at(-1)![0];
    render(<>{said!.message}</>);
    expect(screen.getByTestId("env-pull-conflict")).toHaveTextContent("sales/domain.yaml");
    expect(screen.getByTestId("env-pull-conflicts")).toHaveTextContent("overwriting 1 object(s)");
  });

  it("names the generated views whose SQL from the remote is not used", async () => {
    // REQ-2281: nothing collided, and somebody's SQL still did not arrive.
    mockPull.mockResolvedValue({
      applied: true,
      report: {
        added: 0,
        changed: 0,
        removed: 0,
        base: "abc1234",
        compared: true,
        conflicts: [],
        kept_generated: ["sales.sales_figures"],
      },
      sync: syncOf(),
    });
    render(<EnvironmentsTab title="Admin — Environments" />);
    await openEnv("dev");
    fireEvent.click(await screen.findByTestId("env-panel-pull-dev"));
    await waitFor(() => expect(notifications.show).toHaveBeenCalled());
    const said = vi.mocked(notifications.show).mock.calls.at(-1)![0];
    render(<>{said!.message}</>);
    expect(screen.getByTestId("env-pull-kept-generated")).toHaveTextContent("sales.sales_figures");
    expect(screen.queryByTestId("env-pull-conflict")).toBeNull();
  });

  it("names the objects a refused pull collided on", async () => {
    // REQ-1556: "the two lines diverged" is not a statement about any particular object, and the
    // objects are what whoever has to decide is deciding about.
    mockPull.mockRejectedValue(
      new DivergedError(
        "'dev' and its remote branch both hold commits the other does not.",
        "abc",
        [{ path: "sales/domain.yaml", source: "changed", target: "removed" }],
      ),
    );
    render(<EnvironmentsTab title="Admin — Environments" />);
    await openEnv("dev");
    fireEvent.click(await screen.findByTestId("env-panel-pull-dev"));
    await waitFor(() => expect(notifications.show).toHaveBeenCalled());
    const said = vi.mocked(notifications.show).mock.calls.at(-1)![0];
    render(<>{said!.message}</>);
    expect(screen.getByTestId("env-pull-conflict")).toHaveTextContent(
      "source changed it, target removed it",
    );
  });

  it("creates a branch of the environment that was chosen to branch from", async () => {
    mockCreate.mockResolvedValue({
      environment: env("feature"),
      copy: { added: 3, changed: 0, removed: 0 },
    });
    render(<EnvironmentsTab title="Admin — Environments" />);
    // REQ-2277: the header's New environment opens the form in the panel.
    fireEvent.click(await screen.findByTestId("env-create-open"));
    fireEvent.change(await screen.findByTestId("env-new-name"), {
      target: { value: "feature" },
    });
    fireEvent.click(screen.getByTestId("env-create"));
    await waitFor(() =>
      expect(mockCreate).toHaveBeenCalledWith("acme", {
        name: "feature",
        from_env: "prod",
        // REQ-1942: nobody touched the data mode, so the new environment does NOT copy prod's
        // connections. The safe answer is the default.
        data_mode: "unbound",
      }),
    );
  });

  it("badges the environment an inheriting environment took its connections from", async () => {
    // REQ-1538: the fact worth marking is the inheritance, and the badge names WHICH environment
    // supplies the connections — "dev" alone would not say where a query in it actually lands.
    mockList.mockResolvedValue([env("prod"), env("dev", { parent: "prod", data_mode: "inherit" })]);
    render(<EnvironmentsTab title="Admin — Environments" />);
    expect(await screen.findByTestId("env-inherits-dev")).toHaveTextContent("Inherited from prod");
    expect(screen.queryByTestId("env-inherits-prod")).toBeNull();
  });

  it("previews without merging", async () => {
    mockPreview.mockResolvedValue({
      report: { added: 2, changed: 1, removed: 0 },
      applied: false,
      requires_approval: false,
    });
    render(<EnvironmentsTab title="Admin — Environments" />);
    // REQ-1549: the button belongs to the environment being merged, and it goes back to the one it
    // was branched from — so dev's merge is previewed against prod with nothing else chosen.
    await openEnv("dev");
    fireEvent.click(await screen.findByTestId("env-panel-merge-dev"));
    fireEvent.click(await screen.findByTestId("env-merge-preview-run"));
    await waitFor(() => expect(mockPreview).toHaveBeenCalledWith("acme", "prod", "dev", false, []));
    expect(mockMerge).not.toHaveBeenCalled();
    expect(await screen.findByTestId("env-merge-preview")).toHaveTextContent("+2 / ~1 / -0");
  });

  // REQ-1555: which of the target's own work this merge would carry away. Named, never offered to
  // be resolved — the merge applies the source either way, and the value is the signal.
  it("names the objects both environments changed since they parted", async () => {
    mockPreview.mockResolvedValue({
      report: {
        added: 0,
        changed: 1,
        removed: 0,
        base: "abc1234",
        compared: true,
        conflicts: [{ path: "sales/domain.yaml", source: "changed", target: "changed" }],
      },
      applied: false,
      requires_approval: false,
    });
    render(<EnvironmentsTab title="Admin — Environments" />);
    await openEnv("dev");
    fireEvent.click(await screen.findByTestId("env-panel-merge-dev"));
    fireEvent.click(await screen.findByTestId("env-merge-preview-run"));
    const named = await screen.findByTestId("env-merge-conflicts");
    expect(named).toHaveTextContent("sales/domain.yaml");
    expect(named).toHaveTextContent("source changed it, target changed it");
    // Nothing to choose: reporting a conflict is not a resolution UI.
    expect(screen.queryByTestId("env-merge-conflict-resolve")).toBeNull();
  });

  it("says nothing about conflicts when the two lines collided nowhere", async () => {
    mockPreview.mockResolvedValue({
      report: { added: 2, changed: 0, removed: 0, base: "abc1234", compared: true, conflicts: [] },
      applied: false,
      requires_approval: false,
    });
    render(<EnvironmentsTab title="Admin — Environments" />);
    await openEnv("dev");
    fireEvent.click(await screen.findByTestId("env-panel-merge-dev"));
    fireEvent.click(await screen.findByTestId("env-merge-preview-run"));
    await screen.findByTestId("env-merge-preview");
    expect(screen.queryByTestId("env-merge-conflicts")).toBeNull();
    expect(screen.queryByTestId("env-merge-not-compared")).toBeNull();
  });

  it("distinguishes nothing compared from nothing conflicting", async () => {
    // Two environments each rooted by their own baseline share no ancestor, so the question could
    // not be asked. An empty list there is not a clean merge and must not read as one.
    mockPreview.mockResolvedValue({
      report: { added: 3, changed: 0, removed: 0, base: null, compared: false, conflicts: [] },
      applied: false,
      requires_approval: false,
    });
    render(<EnvironmentsTab title="Admin — Environments" />);
    await openEnv("dev");
    fireEvent.click(await screen.findByTestId("env-panel-merge-dev"));
    fireEvent.click(await screen.findByTestId("env-merge-preview-run"));
    expect(await screen.findByTestId("env-merge-not-compared")).toHaveTextContent(
      "share no common ancestor",
    );
    expect(screen.queryByTestId("env-merge-conflicts")).toBeNull();
  });

  it("proposes rather than merges into a protected environment", async () => {
    // The merge is not refused — it becomes a request somebody else decides, so the button says so
    // before it is pressed (REQ-1504).
    mockMerge.mockResolvedValue({ applied: false, requires_approval: true });
    render(<EnvironmentsTab title="Admin — Environments" />);
    await openEnv("dev");
    fireEvent.click(await screen.findByTestId("env-panel-merge-dev"));
    expect(await screen.findByTestId("env-merge-run")).toHaveTextContent("Propose");
    fireEvent.change(screen.getByTestId("env-merge-message"), {
      target: { value: "adds the tag domain" },
    });
    fireEvent.click(screen.getByTestId("env-merge-run"));
    await waitFor(() =>
      expect(mockMerge).toHaveBeenCalledWith("acme", "prod", {
        from_env: "dev",
        removals: false,
        selection: null,
        message: "adds the tag domain",
        retire_source: false,
        retire_remote: false,
      }),
    );
  });

  it("names the generated views the merge writes again", async () => {
    // REQ-2281: a generated view's SQL is what the target generates, not what the source holds.
    mockPreview.mockResolvedValueOnce({
      report: { added: 1, changed: 0, removed: 0, regenerated: ["sales.sales_figures"] },
      applied: false,
      requires_approval: false,
    });
    render(<EnvironmentsTab title="Admin — Environments" />);
    await openEnv("dev");
    fireEvent.click(await screen.findByTestId("env-panel-merge-dev"));
    fireEvent.click(await screen.findByTestId("env-merge-preview-run"));
    expect(await screen.findByTestId("env-merge-regenerated")).toHaveTextContent(
      "sales.sales_figures",
    );
  });

  it("scopes the merge to the objects that were ticked", async () => {
    // REQ-1506: promoting one corrected metric does not require promoting every other change.
    // The preview names the objects; ticking one scopes the merge to it, and the next preview
    // says what that selection required.
    mockPreview.mockResolvedValueOnce({
      report: {
        added: 1,
        changed: 1,
        removed: 0,
        paths: { added: ["metrics/revenue.yaml"], changed: ["sales/domain.yaml"], removed: [] },
        pulled_in: [],
      },
      applied: false,
      requires_approval: false,
    });
    mockPreview.mockResolvedValueOnce({
      report: {
        added: 2,
        changed: 0,
        removed: 0,
        paths: {
          added: ["metrics/revenue.yaml", "sales/tables/Order.yaml"],
          changed: [],
          removed: [],
        },
        selection: ["metrics/revenue.yaml"],
        pulled_in: ["sales/tables/Order.yaml"],
      },
      applied: false,
      requires_approval: false,
    });
    mockMerge.mockResolvedValue({ applied: true, requires_approval: false });
    render(<EnvironmentsTab title="Admin — Environments" />);
    await openEnv("dev");
    fireEvent.click(await screen.findByTestId("env-panel-merge-dev"));
    fireEvent.click(await screen.findByTestId("env-merge-preview-run"));
    fireEvent.click(await screen.findByTestId("env-merge-select-metrics/revenue.yaml"));
    fireEvent.click(screen.getByTestId("env-merge-preview-run"));
    await waitFor(() =>
      expect(mockPreview).toHaveBeenLastCalledWith("acme", "prod", "dev", false, [
        "metrics/revenue.yaml",
      ]),
    );
    expect(await screen.findByTestId("env-merge-pulled-in")).toHaveTextContent(
      "sales/tables/Order.yaml",
    );
    // What the selection pulled in is named, not offered as a second thing to tick.
    expect(screen.queryByTestId("env-merge-select-sales/tables/Order.yaml")).toBeNull();
    fireEvent.change(screen.getByTestId("env-merge-message"), { target: { value: "fix revenue" } });
    fireEvent.click(screen.getByTestId("env-merge-run"));
    await waitFor(() =>
      expect(mockMerge).toHaveBeenCalledWith(
        "acme",
        "prod",
        expect.objectContaining({ selection: ["metrics/revenue.yaml"] }),
      ),
    );
  });

  it("will not merge until the comment is written", async () => {
    // REQ-1550: the merge lands as one squashed commit, so a blank comment would leave the range
    // of work with no account of itself. The server refuses it; pressing Merge without one marks
    // the comment and sends nothing (REQ-1968: the button is never disabled by the empty field).
    render(<EnvironmentsTab title="Admin — Environments" />);
    await openEnv("dev");
    fireEvent.click(await screen.findByTestId("env-panel-merge-dev"));
    const run = await screen.findByTestId("env-merge-run");
    expect(run).toBeEnabled();
    fireEvent.change(screen.getByTestId("env-merge-message"), { target: { value: "   " } });
    fireEvent.click(run);
    expect(screen.getByTestId("env-merge-message")).toHaveAttribute("aria-invalid", "true");
    fireEvent.click(screen.getByTestId("env-merge-review"));
    expect(mockMerge).not.toHaveBeenCalled();
    expect(mockReview).not.toHaveBeenCalled();
    fireEvent.change(screen.getByTestId("env-merge-message"), { target: { value: "ship it" } });
    expect(screen.getByTestId("env-merge-message")).not.toHaveAttribute("aria-invalid", "true");
  });

  it("marks a missing name when Create is pressed, and creates nothing", async () => {
    // REQ-1968: Create is never disabled by the empty name; pressing it marks the name.
    render(<EnvironmentsTab title="Admin — Environments" />);
    fireEvent.click(await screen.findByTestId("env-create-open"));
    const create = await screen.findByTestId("env-create");
    expect(create).toBeEnabled();
    fireEvent.click(create);
    expect(mockCreate).not.toHaveBeenCalled();
    expect(screen.getByTestId("env-new-name")).toHaveAttribute("aria-invalid", "true");
    expect(screen.getByTestId("env-new-name")).toHaveFocus();
  });

  it("offers deleting the remote branch only underneath deleting the environment", async () => {
    // REQ-1550: the remote copy is what survives a lost volume, so deleting it while the
    // environment stands is never on screen — the option hangs off the one above it.
    mockMerge.mockResolvedValue({ applied: true, requires_approval: false });
    render(<EnvironmentsTab title="Admin — Environments" />);
    await openEnv("dev");
    fireEvent.click(await screen.findByTestId("env-panel-merge-dev"));
    expect(await screen.findByTestId("env-merge-retire")).toBeInTheDocument();
    expect(screen.queryByTestId("env-merge-retire-remote")).toBeNull();
    fireEvent.click(screen.getByTestId("env-merge-retire"));
    fireEvent.click(await screen.findByTestId("env-merge-retire-remote"));
    fireEvent.change(screen.getByTestId("env-merge-message"), { target: { value: "ship it" } });
    fireEvent.click(screen.getByTestId("env-merge-run"));
    await waitFor(() =>
      expect(mockMerge).toHaveBeenCalledWith("acme", "prod", {
        from_env: "dev",
        removals: false,
        selection: null,
        message: "ship it",
        retire_source: true,
        retire_remote: true,
      }),
    );
  });

  it("unchecks the remote branch when the environment is left standing", async () => {
    render(<EnvironmentsTab title="Admin — Environments" />);
    await openEnv("dev");
    fireEvent.click(await screen.findByTestId("env-panel-merge-dev"));
    fireEvent.click(await screen.findByTestId("env-merge-retire"));
    fireEvent.click(await screen.findByTestId("env-merge-retire-remote"));
    fireEvent.click(screen.getByTestId("env-merge-retire"));
    fireEvent.click(screen.getByTestId("env-merge-retire"));
    expect(screen.getByTestId("env-merge-retire-remote")).not.toBeChecked();
  });

  it("asks the git host for a review of the same pair the merge would use", async () => {
    // REQ-1551: where the target branch is governed by pull requests, an approval recorded here
    // decides nothing — the review has to happen where the push will be refused.
    mockReview.mockResolvedValue({
      pull_request: {
        url: "https://github.com/acme/model/pull/4",
        number: 4,
        new: true,
        reviewers: ["ann-gh"],
      },
      reviewers: { sales: ["ann-gh"] },
      pushed: "abc123",
      sync: {
        local: "abc123",
        remote: "abc123",
        ahead: 0,
        behind: 0,
        diverged: false,
        unsynced: false,
      },
    });
    render(<EnvironmentsTab title="Admin — Environments" />);
    await openEnv("dev");
    fireEvent.click(await screen.findByTestId("env-panel-merge-dev"));
    fireEvent.change(await screen.findByTestId("env-merge-message"), {
      target: { value: "adds the tag domain" },
    });
    fireEvent.click(screen.getByTestId("env-merge-review"));
    await waitFor(() =>
      expect(mockReview).toHaveBeenCalledWith("acme", "dev", {
        message: "adds the tag domain",
        into: "prod",
      }),
    );
    expect(mockMerge).not.toHaveBeenCalled();
  });

  it("has nowhere to send an environment that was not branched from another", async () => {
    // REQ-1549: prod is where branches come from, so nothing is chosen for it and the merge waits
    // on a target rather than defaulting to one.
    render(<EnvironmentsTab title="Admin — Environments" />);
    await openEnv("prod");
    fireEvent.click(await screen.findByTestId("env-panel-merge-prod"));
    expect(await screen.findByTestId("env-merge-no-target")).toBeInTheDocument();
    // REQ-1968: pressing Preview or Merge marks the missing target and sends nothing.
    fireEvent.click(screen.getByTestId("env-merge-preview-run"));
    expect(mockPreview).not.toHaveBeenCalled();
    expect(screen.getByTestId("env-merge-into")).toHaveAttribute("aria-invalid", "true");
    fireEvent.change(screen.getByTestId("env-merge-message"), { target: { value: "ship it" } });
    fireEvent.click(screen.getByTestId("env-merge-run"));
    expect(mockMerge).not.toHaveBeenCalled();
  });

  it("explains the two choices that decide how an environment behaves", async () => {
    // The data mode and Protected each change what the platform will do later, and neither says
    // so from its label alone (REQ-1504, REQ-1942).
    mockList.mockResolvedValue([env("prod", { protected: true }), env("dev")]);
    render(<EnvironmentsTab title="Admin — Environments" />);
    fireEvent.click(await screen.findByTestId("env-create-open"));
    expect(
      await screen.findByRole("img", { name: /Where the new environment's data comes from/ }),
    ).toBeInTheDocument();
    expect(screen.getByTestId("env-protected-help")).toBeInTheDocument();
  });

  it("creates an environment in the data mode that was chosen", async () => {
    // REQ-1942: every data mode is offered at creation, and the chosen one is what is sent.
    mockCreate.mockResolvedValue({
      environment: env("qa"),
      copy: { added: 3, changed: 0, removed: 0 },
    });
    render(<EnvironmentsTab title="Admin — Environments" />);
    // REQ-2277: the header's New environment opens the form in the panel.
    fireEvent.click(await screen.findByTestId("env-create-open"));
    fireEvent.change(await screen.findByTestId("env-new-name"), { target: { value: "qa" } });
    fireEvent.click(screen.getByRole("textbox", { name: /^Data/ }));
    for (const label of ["Inherit", "Unbound", "Test (fake)", "Test (synthetic)"]) {
      expect(await screen.findByRole("option", { name: label, hidden: true })).toBeInTheDocument();
    }
    fireEvent.click(screen.getByRole("option", { name: "Test (fake)", hidden: true }));
    expect(
      await screen.findByText(
        "The parent's rows, with every column that declares a fake read through it.",
      ),
    ).toBeInTheDocument();
    fireEvent.click(screen.getByTestId("env-create"));
    await waitFor(() =>
      expect(mockCreate).toHaveBeenCalledWith("acme", {
        name: "qa",
        from_env: "prod",
        data_mode: "test_fake",
      }),
    );
  });

  it("does not offer an administrator's controls to a member", async () => {
    auth.capabilities = [];
    render(<EnvironmentsTab title="Admin — Environments" />);
    await openEnv("dev");
    expect(await screen.findByTestId("env-panel-merge-dev")).toBeInTheDocument();
    expect(screen.queryByTestId("env-panel-delete-dev")).toBeNull();
    // REQ-1529: the choice stays visible, set to Inherit and disabled — inheriting is the only kind
    // of environment a non-administering member may create, and hiding it would send a request the
    // server answers 403 with nothing on screen to explain it.
    fireEvent.click(screen.getByTestId("env-create-open"));
    const mode = (await screen.findByTestId("env-new-data-mode")) as HTMLInputElement;
    expect(mode.value).toBe("Inherit");
    expect(mode.disabled).toBe(true);
  });

  it("creates an inheriting environment when a member without environment_management creates one", async () => {
    auth.capabilities = [];
    mockCreate.mockResolvedValue({
      environment: env("feature"),
      copy: { added: 3, changed: 0, removed: 0 },
    });
    render(<EnvironmentsTab title="Admin — Environments" />);
    // REQ-2277: the header's New environment opens the form in the panel.
    fireEvent.click(await screen.findByTestId("env-create-open"));
    fireEvent.change(await screen.findByTestId("env-new-name"), { target: { value: "feature" } });
    fireEvent.click(screen.getByTestId("env-create"));
    await waitFor(() =>
      expect(mockCreate).toHaveBeenCalledWith("acme", {
        name: "feature",
        from_env: "prod",
        data_mode: "inherit",
      }),
    );
  });
});

describe("EnvironmentsTab -- Synthetic data with no environment to hold a dataset", () => {
  it("takes the reader to the create form, on the Environments tab", async () => {
    mockList.mockResolvedValue([env("prod", { protected: true })]);
    mockSync.mockResolvedValue({ remote_configured: true, branches: { prod: syncOf() } });
    render(<EnvironmentsTab title="Admin — Environments" />);
    fireEvent.click(await screen.findByRole("tab", { name: "Synthetic data" }));
    fireEvent.click(await screen.findByTestId("synthetic-create-env"));
    expect(screen.getByRole("tab", { name: "Environments" })).toHaveAttribute(
      "aria-selected",
      "true",
    );
    await waitFor(() => expect(screen.getByTestId("env-new-name")).toHaveFocus());
    // The page's one create flow: no second form was opened for it.
    expect(screen.getAllByTestId("env-create")).toHaveLength(1);
  });
});
