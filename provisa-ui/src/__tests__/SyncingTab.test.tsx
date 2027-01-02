// Copyright (c) 2026 Kenneth Stott
// Canary: 7a2c9e41-3f68-4b05-8d1e-c4b2a9f07e36
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2247: the Syncing page, which replaces the Catalogs panel and the Metadata Export screen
// (REQ-2122, REQ-1074). One list under three headings by type; an entry opens in the detail
// panel, where it is created, edited, tested and, for a data catalog that exports, published now.
//
// What is asserted is what a wrong page gets wrong silently: an entry listed under the wrong
// heading, sending back a credential the user never typed (which would overwrite the stored one
// with an empty string), offering Publish now for an entry whose Export is off or for a type that
// has no publish, losing an entry's export settings, and hiding the reason a run was refused.

import { describe, it, expect, vi, beforeEach } from "vitest";
import { render, screen, waitFor, fireEvent, within } from "../test-utils/render";
import { SyncingTab } from "../components/admin/syncing/SyncingTab";
import type { PublishOutcome, SyncEntry, SyncingState } from "../api/syncing";

vi.mock("../api/syncing", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../api/syncing")>()),
  fetchSyncing: vi.fn(),
  setSyncing: vi.fn(),
  checkEntry: vi.fn(),
  publishEntry: vi.fn(),
  runImport: vi.fn(),
}));

vi.mock("../hooks/useAdminQueries", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../hooks/useAdminQueries")>()),
  useDomains: () => ({
    domains: ["sales", "meta", "ontology", "ops", "finance"].map((id) => ({ id })),
    loading: false,
    error: undefined,
    refetch: vi.fn(),
  }),
}));

import {
  checkEntry,
  fetchSyncing,
  publishEntry,
  runImport,
  setSyncing,
  SyncingRefused,
  type ImportRun,
} from "../api/syncing";

// A name is a link for a viewer who may open its page (EntityLink); this one may open none.
vi.mock("../context/AuthContext", () => ({ useAuth: () => ({ capabilities: [] }) }));

const mockFetch = vi.mocked(fetchSyncing);
const mockSet = vi.mocked(setSyncing);
const mockCheck = vi.mocked(checkEntry);
const mockPublish = vi.mocked(publishEntry);
const mockRunImport = vi.mocked(runImport);

const MARQUEZ: SyncEntry = {
  id: "marquez",
  type: "data_catalog",
  direction: "export",
  provider: "openlineage",
  endpoint: "http://marquez:5000",
  auth_mode: "api_key",
  username: "",
  entra_tenant_id: "",
  entra_client_id: "",
  gcp_project: "",
  gcp_location: "",
  aws_region: "",
  datazone_domain_id: "",
  timeout_seconds: 30,
  domains: ["sales"],
  role: "steward",
  datazone_project_id: "",
  delta_share: false,
  export_cron: "",
  import_cron: "",
  api_key_set: true,
  token_set: false,
  entra_client_secret_set: false,
  google_service_account_json_set: false,
  aws_access_key_id_set: false,
  aws_secret_access_key_set: false,
  last_run: null,
  last_import: null,
  products: [],
};

/** When a recorded run ran, and what started it. */
const RAN = {
  trigger: "manual",
  started_at: "2027-01-02T08:00:00+00:00",
  finished_at: "2027-01-02T08:00:05+00:00",
} as const;

const TERMS: SyncEntry = {
  ...MARQUEZ,
  id: "terms",
  type: "ontology",
  direction: "import",
  provider: "",
  endpoint: "",
  domains: [],
  role: null,
  api_key_set: false,
};

const OWN: SyncEntry = { ...TERMS, id: "own", type: "custom", direction: "both" };

function state(entries: SyncEntry[] = [MARQUEZ], over: Partial<SyncingState> = {}): SyncingState {
  return {
    entitled: true,
    required_tier: "premium",
    providers: ["atlan", "atlas", "datazone", "openlineage", "unity_catalog"],
    beta_providers: ["atlan"],
    publishable_roles: ["analyst", "steward"],
    entries,
    ...over,
  };
}

const SAVED = { success: true, entries: ["marquez"] };

/** Picks ``option`` in the Select whose test id is ``testId``. */
async function pick(testId: string, option: string) {
  fireEvent.click(screen.getByTestId(testId));
  fireEvent.click(await screen.findByRole("option", { name: option, hidden: true }));
}

async function open(id: string) {
  fireEvent.click(await screen.findByTestId(`syncing-row-${id}`));
}

describe("SyncingTab", () => {
  beforeEach(() => {
    mockFetch.mockReset();
    mockSet.mockReset();
    mockCheck.mockReset();
    mockPublish.mockReset();
    mockRunImport.mockReset();
    mockSet.mockResolvedValue(SAVED);
  });

  it("draws no page title: its help is at the foot of the section's list", async () => {
    mockFetch.mockResolvedValue(state([MARQUEZ]));
    render(<SyncingTab />);
    await screen.findByTestId("syncing-section-data_catalog");
    expect(await screen.findByTestId("syncing-filter")).toBeInTheDocument();
    expect(screen.queryByTestId("page-title")).toBeNull();
  });

  it("lists every entry under the heading of its type", async () => {
    mockFetch.mockResolvedValue(state([MARQUEZ, { ...MARQUEZ, id: "marquez-lab" }, TERMS, OWN]));
    render(<SyncingTab />);

    const catalogs = await screen.findByTestId("syncing-section-data_catalog");
    expect(within(catalogs).getByRole("heading", { name: "Data Catalog" })).toBeInTheDocument();
    expect(within(catalogs).getByTestId("syncing-row-marquez")).toBeInTheDocument();
    expect(within(catalogs).getByTestId("syncing-row-marquez-lab")).toBeInTheDocument();
    const ontology = screen.getByTestId("syncing-section-ontology");
    expect(within(ontology).getByRole("heading", { name: "Ontology" })).toBeInTheDocument();
    expect(within(ontology).getByTestId("syncing-row-terms")).toBeInTheDocument();
    const custom = screen.getByTestId("syncing-section-custom");
    expect(within(custom).getByRole("heading", { name: "Custom" })).toBeInTheDocument();
    expect(within(custom).getByTestId("syncing-row-own")).toBeInTheDocument();
    // Each row says its direction.
    expect(screen.getByTestId("syncing-row-terms")).toHaveTextContent("Import");
    expect(screen.getByTestId("syncing-row-own")).toHaveTextContent("Export and Import");
  });

  it("says a heading with no entries is empty", async () => {
    mockFetch.mockResolvedValue(state([MARQUEZ]));
    render(<SyncingTab />);

    expect(await screen.findByTestId("syncing-none-ontology")).toBeInTheDocument();
    expect(screen.getByTestId("syncing-none-custom")).toBeInTheDocument();
  });

  it("names a provider not yet proven against a live catalog as beta", async () => {
    mockFetch.mockResolvedValue(state([{ ...MARQUEZ, id: "atlan-prod", provider: "atlan" }]));
    render(<SyncingTab />);

    expect(await screen.findByTestId("syncing-row-atlan-prod")).toHaveTextContent("atlan (beta)");
  });

  // --- creating each type -----------------------------------------------------------------------

  it("creates a data catalog with its connection, direction and export settings", async () => {
    mockFetch.mockResolvedValue(state([]));
    render(<SyncingTab />);

    fireEvent.click(await screen.findByTestId("syncing-add"));
    fireEvent.change(screen.getByTestId("syncing-name"), { target: { value: "om" } });
    await pick("syncing-provider", "openlineage");
    fireEvent.change(screen.getByTestId("syncing-endpoint"), {
      target: { value: "http://om:8585" },
    });
    await pick("syncing-direction", "Export and Import");
    await pick("syncing-role", "analyst");
    fireEvent.click(screen.getByTestId("syncing-save"));

    await waitFor(() => expect(mockSet).toHaveBeenCalledTimes(1));
    const [sent] = mockSet.mock.calls[0][0].entries;
    expect([sent.id, sent.type, sent.direction, sent.provider, sent.endpoint, sent.role]).toEqual([
      "om",
      "data_catalog",
      "both",
      "openlineage",
      "http://om:8585",
      "analyst",
    ]);
    expect("last_run" in sent).toBe(false);
  });

  it.each([
    ["Ontology", "ontology"],
    ["Custom", "custom"],
  ])("creates an %s entry with no provider or export settings", async (label, type) => {
    mockFetch.mockResolvedValue(state([MARQUEZ]));
    render(<SyncingTab />);

    fireEvent.click(await screen.findByTestId("syncing-add"));
    fireEvent.change(screen.getByTestId("syncing-name"), { target: { value: "terms" } });
    await pick("syncing-type", label);
    expect(screen.queryByTestId("syncing-provider")).toBeNull();
    expect(screen.queryByTestId("syncing-endpoint")).toBeNull();
    await pick("syncing-direction", "Export");
    // Export of an ontology or custom entry is not a data catalog's publish: no role is asked.
    expect(screen.queryByTestId("syncing-role")).toBeNull();
    fireEvent.click(screen.getByTestId("syncing-save"));

    await waitFor(() => expect(mockSet).toHaveBeenCalledTimes(1));
    const entries = mockSet.mock.calls[0][0].entries;
    expect(entries.map((e) => e.id)).toEqual(["marquez", "terms"]);
    const made = entries[1];
    expect([made.type, made.direction, made.provider, made.role]).toEqual([
      type,
      "export",
      "",
      null,
    ]);
  });

  it.each([
    ["Ontology", "ontology"],
    ["Custom", "custom"],
  ])(
    "%s: a new entry whose direction is not chosen starts as Import, not a data catalog's Export",
    async (label, type) => {
      mockFetch.mockResolvedValue(state([]));
      render(<SyncingTab />);

      fireEvent.click(await screen.findByTestId("syncing-add"));
      fireEvent.change(screen.getByTestId("syncing-name"), { target: { value: "terms" } });
      await pick("syncing-type", label);
      fireEvent.click(screen.getByTestId("syncing-save"));

      await waitFor(() => expect(mockSet).toHaveBeenCalledTimes(1));
      const [made] = mockSet.mock.calls[0][0].entries;
      expect([made.type, made.direction]).toEqual([type, "import"]);
    },
  );

  it("keeps a direction the user chose when the type is changed afterwards", async () => {
    mockFetch.mockResolvedValue(state([]));
    render(<SyncingTab />);

    fireEvent.click(await screen.findByTestId("syncing-add"));
    fireEvent.change(screen.getByTestId("syncing-name"), { target: { value: "terms" } });
    await pick("syncing-direction", "Export and Import");
    await pick("syncing-type", "Ontology");
    fireEvent.click(screen.getByTestId("syncing-save"));

    await waitFor(() => expect(mockSet).toHaveBeenCalledTimes(1));
    const [made] = mockSet.mock.calls[0][0].entries;
    expect([made.type, made.direction]).toEqual(["ontology", "both"]);
  });

  // --- editing each type ------------------------------------------------------------------------

  it("edits a data catalog without sending a credential the user did not type", async () => {
    mockFetch.mockResolvedValue(state([MARQUEZ, { ...MARQUEZ, id: "marquez-lab" }]));
    render(<SyncingTab />);

    await open("marquez");
    fireEvent.click(await screen.findByTestId("syncing-edit"));
    expect(screen.getByTestId("syncing-api-key")).toHaveValue("");
    fireEvent.change(screen.getByTestId("syncing-endpoint"), {
      target: { value: "http://marquez:5001" },
    });
    fireEvent.click(screen.getByTestId("syncing-save"));

    await waitFor(() => expect(mockSet).toHaveBeenCalledTimes(1));
    const [sent, other] = mockSet.mock.calls[0][0].entries;
    expect([sent.id, sent.endpoint, sent.domains, sent.role]).toEqual([
      "marquez",
      "http://marquez:5001",
      ["sales"],
      "steward",
    ]);
    expect("api_key" in sent).toBe(false);
    expect("api_key" in other).toBe(false);
  });

  it("sends a credential the user did type, for that entry only", async () => {
    mockFetch.mockResolvedValue(state([MARQUEZ, { ...MARQUEZ, id: "marquez-lab" }]));
    render(<SyncingTab />);

    await open("marquez-lab");
    fireEvent.click(await screen.findByTestId("syncing-edit"));
    fireEvent.change(screen.getByTestId("syncing-api-key"), { target: { value: "typed" } });
    fireEvent.click(screen.getByTestId("syncing-save"));

    await waitFor(() => expect(mockSet).toHaveBeenCalledTimes(1));
    const byId = Object.fromEntries(mockSet.mock.calls[0][0].entries.map((e) => [e.id, e]));
    expect(byId["marquez-lab"].api_key).toBe("typed");
    expect("api_key" in byId.marquez).toBe(false);
  });

  it.each([
    ["ontology", TERMS],
    ["custom", OWN],
  ])("edits the direction of a %s entry", async (_, entry) => {
    mockFetch.mockResolvedValue(state([MARQUEZ, entry]));
    render(<SyncingTab />);

    await open(entry.id);
    fireEvent.click(await screen.findByTestId("syncing-edit"));
    // A kept entry's name and type are its own.
    expect(screen.getByTestId("syncing-name")).toBeDisabled();
    expect(screen.getByTestId("syncing-type")).toBeDisabled();
    await pick("syncing-direction", "Export and Import");
    fireEvent.click(screen.getByTestId("syncing-save"));

    await waitFor(() => expect(mockSet).toHaveBeenCalledTimes(1));
    const sent = mockSet.mock.calls[0][0].entries.find((e) => e.id === entry.id);
    expect([sent?.type, sent?.direction]).toEqual([entry.type, "both"]);
  });

  it("offers the user's domains for an entry, never a system domain", async () => {
    mockFetch.mockResolvedValue(state([]));
    render(<SyncingTab />);

    fireEvent.click(await screen.findByTestId("syncing-add"));
    fireEvent.click(screen.getByTestId("syncing-domains"));
    expect(await screen.findByRole("option", { name: "sales", hidden: true })).toBeInTheDocument();
    for (const system of ["meta", "ontology", "ops"])
      expect(screen.queryByRole("option", { name: system, hidden: true })).toBeNull();
  });

  // --- what each provider asks for ----------------------------------------------------------------

  it("asks for a username and a password when the catalog authenticates with HTTP basic", async () => {
    // Stock Apache Atlas answers a bearer token with 401, so its deployments run `basic`.
    mockFetch.mockResolvedValue(
      state([{ ...MARQUEZ, id: "atlas", provider: "atlas", auth_mode: "basic" }]),
    );
    render(<SyncingTab />);

    await open("atlas");
    fireEvent.click(await screen.findByTestId("syncing-edit"));
    expect(screen.queryByTestId("syncing-api-key")).toBeNull();
    fireEvent.change(screen.getByTestId("syncing-username"), { target: { value: "admin" } });
    fireEvent.change(screen.getByTestId("syncing-token"), { target: { value: "secret" } });
    fireEvent.click(screen.getByTestId("syncing-save"));

    await waitFor(() => expect(mockSet).toHaveBeenCalledTimes(1));
    const [sent] = mockSet.mock.calls[0][0].entries;
    expect([sent.username, sent.token]).toEqual(["admin", "secret"]);
  });

  it("asks a DataZone catalog that exports for its region, domain, keys and owning project", async () => {
    mockFetch.mockResolvedValue(
      state([{ ...MARQUEZ, id: "datazone", provider: "datazone", endpoint: "" }]),
    );
    render(<SyncingTab />);

    await open("datazone");
    fireEvent.click(await screen.findByTestId("syncing-edit"));
    expect(screen.queryByTestId("syncing-endpoint")).toBeNull();
    expect(screen.queryByTestId("syncing-auth-mode")).toBeNull();
    for (const [field, value] of [
      ["aws-region", "us-east-1"],
      ["datazone-domain-id", "dzd_1"],
      ["aws-access-key-id", "AKIA-TYPED"],
      ["datazone-project-id", "prj_1"],
    ]) {
      fireEvent.change(screen.getByTestId(`syncing-${field}`), { target: { value } });
    }
    fireEvent.click(screen.getByTestId("syncing-save"));

    await waitFor(() => expect(mockSet).toHaveBeenCalledTimes(1));
    const [sent] = mockSet.mock.calls[0][0].entries;
    expect([sent.aws_region, sent.datazone_domain_id, sent.datazone_project_id]).toEqual([
      "us-east-1",
      "dzd_1",
      "prj_1",
    ]);
    expect(sent.aws_access_key_id).toBe("AKIA-TYPED");
  });

  it("asks a DataZone catalog that only imports for no owning project", async () => {
    mockFetch.mockResolvedValue(
      state([
        { ...MARQUEZ, id: "datazone", provider: "datazone", endpoint: "", direction: "import" },
      ]),
    );
    render(<SyncingTab />);

    await open("datazone");
    fireEvent.click(await screen.findByTestId("syncing-edit"));
    expect(screen.queryByTestId("syncing-datazone-project-id")).toBeNull();
    expect(screen.queryByTestId("syncing-role")).toBeNull();
  });

  it("offers a Unity Catalog catalog its Delta Share and no endpoint", async () => {
    mockFetch.mockResolvedValue(
      state([{ ...MARQUEZ, id: "uc", provider: "unity_catalog", endpoint: "" }]),
    );
    render(<SyncingTab />);

    await open("uc");
    fireEvent.click(await screen.findByTestId("syncing-edit"));
    expect(screen.queryByTestId("syncing-endpoint")).toBeNull();
    fireEvent.click(screen.getByTestId("syncing-delta-share"));
    fireEvent.click(screen.getByTestId("syncing-save"));

    await waitFor(() => expect(mockSet).toHaveBeenCalledTimes(1));
    expect(mockSet.mock.calls[0][0].entries[0].delta_share).toBe(true);
  });

  // --- read, test, Publish now and the last result ---------------------------------------------------

  it("reads an entry with its credential as set, never its value", async () => {
    mockFetch.mockResolvedValue(state());
    render(<SyncingTab />);

    await open("marquez");
    const read = await screen.findByTestId("syncing-entry-read-marquez");
    expect(read).toHaveTextContent("http://marquez:5000");
    expect(read).toHaveTextContent("steward");
    expect(read).toHaveTextContent("Set");
  });

  it("reports the reason a catalog refused the connection test", async () => {
    mockFetch.mockResolvedValue(state());
    mockCheck.mockResolvedValue({
      id: "marquez",
      provider: "openlineage",
      ok: false,
      error: "ConnectError: Name or service not known",
    });
    render(<SyncingTab />);

    await open("marquez");
    fireEvent.click(await screen.findByTestId("syncing-test"));

    await waitFor(() =>
      expect(screen.getByTestId("syncing-health")).toHaveTextContent("Name or service not known"),
    );
    expect(mockCheck).toHaveBeenCalledWith("marquez");
  });

  it("publishes a data catalog now and shows the result of its last publish", async () => {
    const outcome: PublishOutcome = {
      id: "marquez",
      provider: "openlineage",
      ok: false,
      published: { dataset: 2 },
      total_published: 2,
      errors: [{ asset: "wh.public.orders", message: "422 unknown field type" }],
    };
    mockFetch
      .mockResolvedValueOnce(state())
      .mockResolvedValueOnce(state([{ ...MARQUEZ, last_run: { ...outcome, ...RAN } }]));
    mockPublish.mockResolvedValue({ ok: false, entries: [outcome] });
    render(<SyncingTab />);

    await open("marquez");
    expect(await screen.findByTestId("syncing-never-run")).toBeInTheDocument();
    fireEvent.click(screen.getByTestId("syncing-publish"));

    await waitFor(() => expect(mockPublish).toHaveBeenCalledWith("marquez"));
    const last = await screen.findByTestId("syncing-last-run");
    expect(within(last).getByTestId("syncing-last-run-badge")).toHaveTextContent(
      "2 published, 1 rejected",
    );
    expect(within(last).getByTestId("syncing-last-run-errors")).toHaveTextContent(
      "422 unknown field type",
    );
    // The list shows it too.
    expect(screen.getByTestId("syncing-row-last-run-marquez")).toHaveTextContent("1 rejected");
  });

  it("shows the result of a publish made before this page load", async () => {
    mockFetch.mockResolvedValue(
      state([
        {
          ...MARQUEZ,
          last_run: {
            id: "marquez",
            provider: "openlineage",
            ok: true,
            published: { dataset: 4 },
            total_published: 4,
            errors: [],
            ...RAN,
            trigger: "schedule",
          },
        },
      ]),
    );
    render(<SyncingTab />);

    await open("marquez");
    expect(await screen.findByTestId("syncing-last-run-badge")).toHaveTextContent(
      "4 assets published",
    );
    expect(screen.getByTestId("syncing-last-run-when")).toHaveTextContent("Scheduled run");
    expect(screen.getByTestId("syncing-last-run-time")).toHaveAttribute("datetime", RAN.started_at);
  });

  it.each([
    ["manual", "Run by hand"],
    ["change", "Published on a change"],
  ] as const)("says what started a %s publish", async (trigger, said) => {
    const run = { id: "marquez", provider: "openlineage", ok: true, published: {}, errors: [] };
    mockFetch.mockResolvedValue(
      state([{ ...MARQUEZ, last_run: { ...run, total_published: 0, ...RAN, trigger } }]),
    );
    render(<SyncingTab />);

    await open("marquez");
    expect(await screen.findByTestId("syncing-last-run-when")).toHaveTextContent(said);
  });

  it("offers no Publish now for a data catalog whose Export is off", async () => {
    mockFetch.mockResolvedValue(state([{ ...MARQUEZ, direction: "import", role: null }]));
    render(<SyncingTab />);

    await open("marquez");
    expect(await screen.findByTestId("syncing-test")).toBeInTheDocument();
    expect(screen.queryByTestId("syncing-publish")).toBeNull();
  });

  it.each([
    ["ontology", TERMS],
    ["custom", OWN],
  ])("offers a %s entry no run and no connection test", async (_, entry) => {
    mockFetch.mockResolvedValue(state([{ ...entry, direction: "both" }]));
    render(<SyncingTab />);

    await open(entry.id);
    expect(await screen.findByTestId(`syncing-entry-read-${entry.id}`)).toBeInTheDocument();
    expect(screen.queryByTestId("syncing-publish")).toBeNull();
    expect(screen.queryByTestId("syncing-test")).toBeNull();
  });

  it("below the plan's tier says which plan opens publishing and offers no Publish now", async () => {
    mockFetch.mockResolvedValue(state([MARQUEZ], { entitled: false }));
    render(<SyncingTab />);

    expect(await screen.findByTestId("syncing-not-entitled")).toHaveTextContent("premium");
    await open("marquez");
    expect(await screen.findByTestId("syncing-test")).toBeInTheDocument();
    expect(screen.queryByTestId("syncing-publish")).toBeNull();
  });

  it("duplicates an entry into the create form under a new name, with no credential", async () => {
    mockFetch.mockResolvedValue(
      state([
        {
          ...MARQUEZ,
          last_run: {
            id: "marquez",
            provider: "openlineage",
            ok: true,
            published: { tables: 3 },
            total_published: 3,
            errors: [],
            ...RAN,
          },
        },
      ]),
    );
    render(<SyncingTab />);

    await open("marquez");
    fireEvent.click(await screen.findByTestId("syncing-duplicate"));
    // The create form: name and type are the new entry's to set.
    expect(screen.getByTestId("syncing-name")).toHaveValue("marquez-copy");
    expect(screen.getByTestId("syncing-name")).not.toBeDisabled();
    expect(screen.getByTestId("syncing-endpoint")).toHaveValue("http://marquez:5000");
    expect(screen.getByTestId("syncing-api-key")).toHaveValue("");
    expect(screen.getByTestId("syncing-duplicate-note")).toHaveTextContent("marquez");
    fireEvent.click(screen.getByTestId("syncing-save"));

    await waitFor(() => expect(mockSet).toHaveBeenCalledTimes(1));
    const [kept, made] = mockSet.mock.calls[0][0].entries;
    expect(kept.id).toBe("marquez");
    expect([made.id, made.type, made.direction, made.provider, made.endpoint]).toEqual([
      "marquez-copy",
      "data_catalog",
      "export",
      "openlineage",
      "http://marquez:5000",
    ]);
    expect([made.domains, made.role]).toEqual([["sales"], "steward"]);
    expect("api_key" in made).toBe(false);
    expect("last_run" in made).toBe(false);
  });

  it("says nothing of credentials when the duplicated entry holds none", async () => {
    mockFetch.mockResolvedValue(state([MARQUEZ, TERMS]));
    render(<SyncingTab />);

    await open("terms");
    fireEvent.click(await screen.findByTestId("syncing-duplicate"));
    expect(screen.getByTestId("syncing-name")).toHaveValue("terms-copy");
    expect(screen.queryByTestId("syncing-duplicate-note")).toBeNull();
  });

  it("opens Add empty after a duplicate was opened", async () => {
    mockFetch.mockResolvedValue(state());
    render(<SyncingTab />);

    await open("marquez");
    fireEvent.click(await screen.findByTestId("syncing-duplicate"));
    expect(screen.getByTestId("syncing-name")).toHaveValue("marquez-copy");
    fireEvent.click(screen.getByTestId("syncing-add"));
    expect(screen.getByTestId("syncing-name")).toHaveValue("");
    // No provider picked yet, so none of the duplicated catalog's connection is shown.
    expect(screen.getByTestId("syncing-provider")).toHaveValue("");
    expect(screen.queryByTestId("syncing-endpoint")).toBeNull();
    expect(screen.queryByTestId("syncing-duplicate-note")).toBeNull();
  });

  it("says why a save was refused", async () => {
    mockFetch.mockResolvedValue(state());
    mockSet.mockRejectedValue(new Error("catalog 'marquez' has no endpoint"));
    render(<SyncingTab />);

    await open("marquez");
    fireEvent.click(await screen.findByTestId("syncing-edit"));
    fireEvent.change(screen.getByTestId("syncing-endpoint"), { target: { value: "" } });
    fireEvent.click(screen.getByTestId("syncing-save"));

    expect(await screen.findByText("catalog 'marquez' has no endpoint")).toBeInTheDocument();
  });

  // --- the export schedule (REQ-2247, REQ-1072) -------------------------------------------------

  it("gives each data catalog that exports its own export schedule, and saves it", async () => {
    const lab = { ...MARQUEZ, id: "lab", export_cron: "0 5 * * *" };
    mockFetch.mockResolvedValue(state([MARQUEZ, lab, TERMS]));
    render(<SyncingTab />);

    await open("terms");
    fireEvent.click(await screen.findByTestId("syncing-edit"));
    expect(screen.queryByTestId("syncing-export-cron")).toBeNull();
    fireEvent.click(screen.getByTestId("syncing-cancel"));

    await open("marquez");
    fireEvent.click(await screen.findByTestId("syncing-edit"));
    expect(screen.getByTestId("syncing-export-cron")).toHaveValue("");
    fireEvent.change(screen.getByTestId("syncing-export-cron"), {
      target: { value: "0 * * * *" },
    });
    fireEvent.click(screen.getByTestId("syncing-save"));

    await waitFor(() => expect(mockSet).toHaveBeenCalledTimes(1));
    const body = mockSet.mock.calls[0][0];
    expect(body.entries.map((e) => [e.id, e.export_cron])).toEqual([
      ["marquez", "0 * * * *"],
      ["lab", "0 5 * * *"],
      ["terms", ""],
    ]);
    // No schedule is kept for the organisation as a whole.
    expect(Object.keys(body)).toEqual(["entries"]);
  });

  it("drops the export schedule when the entry stops exporting", async () => {
    mockFetch.mockResolvedValue(
      state([
        { ...MARQUEZ, direction: "both", export_cron: "0 * * * *", import_cron: "0 3 * * *" },
      ]),
    );
    render(<SyncingTab />);

    await open("marquez");
    fireEvent.click(await screen.findByTestId("syncing-edit"));
    await pick("syncing-direction", "Import");
    expect(screen.queryByTestId("syncing-export-cron")).toBeNull();
    fireEvent.click(screen.getByTestId("syncing-save"));

    await waitFor(() => expect(mockSet).toHaveBeenCalledTimes(1));
    const [sent] = mockSet.mock.calls[0][0].entries;
    expect([sent.export_cron, sent.import_cron]).toEqual(["", "0 3 * * *"]);
  });

  it("shows the server's refusal of the export schedule on its field alone", async () => {
    mockFetch.mockResolvedValue(state([{ ...MARQUEZ, direction: "both" }]));
    mockSet.mockRejectedValue(
      new SyncingRefused("hourly is not a cron expression", "marquez", "export_cron"),
    );
    render(<SyncingTab />);

    await open("marquez");
    fireEvent.click(await screen.findByTestId("syncing-edit"));
    fireEvent.change(screen.getByTestId("syncing-export-cron"), { target: { value: "hourly" } });
    fireEvent.click(screen.getByTestId("syncing-save"));

    expect(await screen.findByText("hourly is not a cron expression")).toBeInTheDocument();
    expect(screen.getByTestId("syncing-export-cron")).toHaveAttribute("aria-invalid", "true");
    expect(screen.getByTestId("syncing-import-cron")).not.toHaveAttribute("aria-invalid", "true");
  });

  it("below the plan's tier offers no change to the export schedule", async () => {
    mockFetch.mockResolvedValue(state([MARQUEZ], { entitled: false }));
    render(<SyncingTab />);

    await open("marquez");
    fireEvent.click(await screen.findByTestId("syncing-edit"));
    expect(screen.getByTestId("syncing-export-cron")).toBeDisabled();
  });

  // --- the import schedule, Run import now and the last import (REQ-2247) ----------------------

  it("offers the import schedule only for a data catalog that imports, and saves it", async () => {
    mockFetch.mockResolvedValue(state([MARQUEZ, TERMS]));
    render(<SyncingTab />);

    await open("terms");
    fireEvent.click(await screen.findByTestId("syncing-edit"));
    expect(screen.queryByTestId("syncing-import-cron")).toBeNull();
    fireEvent.click(screen.getByTestId("syncing-cancel"));

    await open("marquez");
    fireEvent.click(await screen.findByTestId("syncing-edit"));
    expect(screen.queryByTestId("syncing-import-cron")).toBeNull();
    await pick("syncing-direction", "Export and Import");
    fireEvent.change(screen.getByTestId("syncing-import-cron"), {
      target: { value: "0 3 * * *" },
    });
    fireEvent.click(screen.getByTestId("syncing-save"));

    await waitFor(() => expect(mockSet).toHaveBeenCalledTimes(1));
    const sent = mockSet.mock.calls[0][0].entries.find((e) => e.id === "marquez");
    expect([sent?.direction, sent?.import_cron]).toEqual(["both", "0 3 * * *"]);
  });

  it("drops the import schedule when the entry stops importing", async () => {
    mockFetch.mockResolvedValue(
      state([{ ...MARQUEZ, direction: "both", import_cron: "0 3 * * *" }]),
    );
    render(<SyncingTab />);

    await open("marquez");
    fireEvent.click(await screen.findByTestId("syncing-edit"));
    expect(screen.getByTestId("syncing-import-cron")).toHaveValue("0 3 * * *");
    await pick("syncing-direction", "Export");
    expect(screen.queryByTestId("syncing-import-cron")).toBeNull();
    fireEvent.click(screen.getByTestId("syncing-save"));

    await waitFor(() => expect(mockSet).toHaveBeenCalledTimes(1));
    expect(mockSet.mock.calls[0][0].entries[0].import_cron).toBe("");
  });

  it("shows the server's refusal of the import schedule on its field", async () => {
    mockFetch.mockResolvedValue(state([{ ...MARQUEZ, direction: "both" }]));
    mockSet.mockRejectedValue(
      new SyncingRefused("nightly is not a cron expression", "marquez", "import_cron"),
    );
    render(<SyncingTab />);

    await open("marquez");
    fireEvent.click(await screen.findByTestId("syncing-edit"));
    fireEvent.change(screen.getByTestId("syncing-import-cron"), { target: { value: "nightly" } });
    fireEvent.click(screen.getByTestId("syncing-save"));

    expect(await screen.findByText("nightly is not a cron expression")).toBeInTheDocument();
    expect(screen.getByTestId("syncing-import-cron")).toHaveAttribute("aria-invalid", "true");
    // Still editing: the refused value is there to correct.
    expect(screen.getByTestId("syncing-import-cron")).toHaveValue("nightly");
  });

  it("runs an import now through the endpoint and reads the entry again", async () => {
    mockFetch.mockResolvedValue(state([{ ...MARQUEZ, direction: "import" }]));
    mockRunImport.mockResolvedValue({
      id: "marquez",
      applied: [],
      held: [],
      left: [],
      last_import: {
        trigger: "manual",
        outcome: "ok",
        applied: [],
        held: [],
        error: null,
        started_at: "2026-11-22T08:00:00+00:00",
        finished_at: "2026-11-22T08:00:01+00:00",
      },
    });
    render(<SyncingTab />);

    await open("marquez");
    expect(await screen.findByTestId("syncing-never-imported")).toBeInTheDocument();
    fireEvent.click(screen.getByTestId("syncing-run-import"));

    await waitFor(() => expect(mockRunImport).toHaveBeenCalledWith("marquez"));
    await waitFor(() => expect(mockFetch).toHaveBeenCalledTimes(2));
  });

  it("says why Run import now failed", async () => {
    mockFetch.mockResolvedValue(state([{ ...MARQUEZ, direction: "import" }]));
    mockRunImport.mockRejectedValue(new Error("reading 'marquez' failed: 403"));
    render(<SyncingTab />);

    await open("marquez");
    fireEvent.click(await screen.findByTestId("syncing-run-import"));

    expect(await screen.findByTestId("syncing-problem")).toHaveTextContent(
      "reading 'marquez' failed: 403",
    );
  });

  it("offers no Run import now for an entry whose Import is off", async () => {
    mockFetch.mockResolvedValue(state([MARQUEZ]));
    render(<SyncingTab />);

    await open("marquez");
    await screen.findByTestId("syncing-edit");
    expect(screen.queryByTestId("syncing-run-import")).toBeNull();
    expect(screen.queryByTestId("syncing-never-imported")).toBeNull();
  });

  it("shows the last import: its outcome, what it applied, and what it held with why", async () => {
    const run: ImportRun = {
      trigger: "schedule",
      outcome: "ok",
      applied: [{ kind: "description", object: "wh.public.orders" }],
      held: [{ kind: "owner", object: "wh.public.orders", reason_code: "no_choice", params: {} }],
      error: null,
      started_at: "2026-11-22T08:00:00+00:00",
      finished_at: "2026-11-22T08:00:01+00:00",
    };
    mockFetch.mockResolvedValue(state([{ ...MARQUEZ, direction: "both", last_import: run }]));
    render(<SyncingTab />);

    await open("marquez");
    const last = await screen.findByTestId("syncing-last-import");
    expect(within(last).getByTestId("syncing-last-import-badge")).toHaveTextContent(
      "Applied 1, held 1",
    );
    expect(within(last).getByTestId("syncing-last-import-when")).toHaveTextContent(
      /^Scheduled run, /,
    );
    const applied = within(last).getByTestId("syncing-last-import-applied");
    expect(within(applied).getByText("Table descriptions")).toBeInTheDocument();
    const held = within(last).getByTestId("syncing-last-import-held");
    expect(within(held).getByText("Owners")).toBeInTheDocument();
    expect(within(held).getByText("No standing choice for this kind")).toBeInTheDocument();
  });

  it("shows a failed import with its error", async () => {
    mockFetch.mockResolvedValue(
      state([
        {
          ...MARQUEZ,
          direction: "import",
          last_import: {
            trigger: "manual",
            outcome: "failed",
            applied: [],
            held: [],
            error: "reading 'marquez' failed: 403",
            started_at: "2026-11-22T08:00:00+00:00",
            finished_at: "2026-11-22T08:00:01+00:00",
          },
        },
      ]),
    );
    render(<SyncingTab />);

    await open("marquez");
    expect(await screen.findByTestId("syncing-last-import-badge")).toHaveTextContent("Failed");
    expect(screen.getByTestId("syncing-last-import-when")).toHaveTextContent(/^Run by hand, /);
    expect(screen.getByTestId("syncing-last-import-error")).toHaveTextContent(
      "reading 'marquez' failed: 403",
    );
  });
});
