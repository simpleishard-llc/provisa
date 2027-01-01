// Copyright (c) 2026 Kenneth Stott
// Canary: 8c41f7d2-5b0e-4e93-a6d8-31b7e90c2f65
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2234: every type the picker offers opens its source's setup on Register tables once saved,
// however that type is saved (createSource, a register route, a form section's own button). The
// types are the descriptor's (generated/sourceTypes.json), so a new one is tested as it is added;
// the ones that declare setup_flow false open their source's read view instead.

import { beforeEach, describe, expect, it, vi } from "vitest";
import { fireEvent, render, screen, waitFor, within } from "../../test-utils/render";
import { sourceFormAnswer, sourceOf } from "../../test-utils/sourceForm";
import generated from "../../generated/sourceTypes.json";
import type { MutationResult, Source } from "../../types/admin";

vi.mock("../../api/admin", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../../api/admin")>()),
  fetchSettings: vi.fn().mockResolvedValue({
    redirect: { enabled: false, threshold: 10000, default_format: "json", ttl: 3600 },
    sampling: { default_sample_size: 1000 },
    cache: { default_ttl: 300 },
    naming: { domain_prefix: false, convention: "none" },
  }),
  fetchSourceReach: vi.fn().mockResolvedValue(null),
  fetchTableUniqueConstraints: vi.fn().mockResolvedValue([]),
}));

vi.mock("../../context/AuthContext", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../../context/AuthContext")>()),
  useAuth: () => ({
    role: "admin",
    actingRoles: "admin",
    selectedRoles: ["admin"],
    capabilities: ["admin"],
    domainAccess: ["*"],
  }),
}));

vi.mock("../../context/DomainFilterContext", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../../context/DomainFilterContext")>()),
  useDomainFilter: () => ({ checkedDomains: ["sales"], domainsEnabled: true }),
}));

vi.mock("../../hooks/useGovdataSubjects", () => ({
  useGovdataSubjects: () => ({ catalog: { subjects: [], linkerSchemas: [] } }),
}));

const ok: MutationResult = { success: true, message: "" };
const DATASET = { ref: "arshid/iris-flower-dataset", title: "Iris", subtitle: "" };

// The server: what it was asked to create, and the sources it lists once the list is read again.
let made: Source[] = [];
let listed: Source[] = [];
const refetch = vi.fn(async () => {
  listed = [...made];
  return { data: { sources: listed } };
});
const createSource = vi.fn(async (input: { id: string; type: string }) => {
  made.push(sourceOf(input.type, { id: input.id }));
  return ok;
});

vi.mock("../../hooks/useAdminQueries", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../../hooks/useAdminQueries")>()),
  useSources: () => ({ sources: listed, loading: false, refetch }),
  useDomains: () => ({ domains: [{ id: "sales" }], loading: false, refetch: vi.fn() }),
  useCreateSource: () => ({ createSource }),
  useUpdateSourceCache: () => ({ updateSourceCache: async () => ok }),
  useUpdateSourceLoadProtection: () => ({ updateSourceLoadProtection: async () => ok }),
  useUpdateSourceAllowedDomains: () => ({ updateSourceAllowedDomains: async () => ok }),
  useSuggestTableAlias: () => ({ suggestTableAlias: async () => "" }),
  useKaggleTokenValidLazy: () => async () => true,
  useKaggleDatasetsLazy: () => async () => [DATASET],
  useStageKaggleDataset: () => ({
    stageKaggleDataset: async (_token: string, _owner: string, _ref: string, id: string) => ({
      success: true,
      message: "",
      suggestedSourceId: id,
      directory: `/data/${id}`,
    }),
  }),
  useTables: () => ({ tables: [], loading: false, refetch: async () => ({}) }),
  useRelationships: () => ({ relationships: [], loading: false, refetch: async () => ({}) }),
  useAvailableSchemas: () => ({ schemas: ["public"], loading: false }),
  useAvailableTables: () => ({ tables: [], loading: false }),
}));

import { SourcesPage } from "../SourcesPage";
import { forgetSourceKinds } from "../sources/sourceKind";

const TYPES = generated.types as { name: string; backend_type: string; setup_flow: boolean }[];

const DBT_OFFER = {
  project: "jaffle",
  adapter: "postgres",
  models: 3,
  commands: 12,
  warehouses: [{ database: "analytics", source_type: "postgresql", source_id: null }],
};

/** The routes that register a source themselves, each with the type it stores one as. */
const REGISTER_ROUTES: Record<string, string> = {
  "/admin/dbt/register": "dbt",
  "/admin/openapi/register": "openapi",
  "/admin/grpc-remote/register": "grpc_remote",
  "/admin/sources/graphql-remote": "graphql_remote",
};

const json = (body: unknown) => new Response(JSON.stringify(body), { status: 200 });

beforeEach(() => {
  made = [];
  listed = [];
  localStorage.clear();
  createSource.mockClear();
  refetch.mockClear();
  forgetSourceKinds();
  vi.spyOn(globalThis, "fetch").mockImplementation(async (request, init) => {
    const url = String(request);
    const type = REGISTER_ROUTES[url];
    if (type && init?.method === "POST") {
      const { source_id } = JSON.parse(String(init.body)) as { source_id: string };
      made.push(sourceOf(type, { id: source_id }));
      return json({});
    }
    if (url === "/admin/dbt/preview") return json(DBT_OFFER);
    if (url.includes("/admin/logs/formats")) return json({ formats: [], presets: [] });
    if (url.includes("/admin/logs/held")) return sourceFormAnswer(url);
    if (url.includes("/admin/source-kinds/")) {
      return json({ cache_ttl_required: false, sentinel_path: true, tables_land: false });
    }
    return json({ configured: true, organisation_mailboxes: true });
  });
});

const panel = () => within(screen.getByTestId("sources-split-panel"));

/** "+ Source" and a type from the picker, its form named `id`. */
async function openNew(type: string, id: string): Promise<void> {
  render(<SourcesPage />);
  fireEvent.click(await screen.findByTestId("sources-add-toggle"));
  fireEvent.click((await screen.findAllByTestId(`source-type-option-${type}`))[0]);
  fireEvent.change(await screen.findByTestId("sources-id-input"), { target: { value: id } });
}

/** Saves the open form as its type is saved: by the form's Save, or, where it has none, by the
 *  section's own button (Kaggle: a token, then a dataset). */
async function save(): Promise<void> {
  if (screen.queryByTestId("sources-submit")) {
    // The form's own submit: what each field must hold is the browser's check, not the page's.
    fireEvent.submit(document.getElementById("sources-new-form")!);
    return;
  }
  fireEvent.change(screen.getByTestId("kaggle-token-input"), { target: { value: "t" } });
  fireEvent.click(screen.getByTestId("kaggle-validate-token-button"));
  fireEvent.focus(await screen.findByTestId("kaggle-dataset-search-input"));
  fireEvent.click(await screen.findByTestId(`kaggle-dataset-${DATASET.ref}`));
  fireEvent.click(await screen.findByTestId("kaggle-register-button"));
}

async function expectSetupOf(id: string): Promise<void> {
  await screen.findByTestId("source-setup-finish-later");
  expect(screen.getByTestId("sources-split-title")).toHaveTextContent(id);
  expect(panel().getByTestId("source-setup-stepper")).toHaveAttribute("data-active", "1");
  expect(panel().getByTestId("register-table-source-select")).toHaveValue(id);
}

describe("a source of every type, once saved", () => {
  it.each(TYPES)("$name", async ({ name, backend_type, setup_flow }) => {
    const id = `new-${name.replace(/_/g, "-")}`;
    await openNew(name, id);
    await save();
    await waitFor(() => expect(made.map((s) => [s.id, s.type])).toEqual([[id, backend_type]]));
    if (setup_flow) {
      await expectSetupOf(id);
      return;
    }
    // Its tables are ones Provisa itself produces: the source read, with no setup.
    expect(await panel().findByTestId("source-detail-edit")).toBeInTheDocument();
    expect(screen.getByTestId("sources-split-title")).toHaveTextContent(id);
    expect(screen.queryByTestId("source-setup-stepper")).toBeNull();
  });
});

describe("the warehouses a dbt source creates beside itself", () => {
  it("are named in a notice, each with a link to its own setup", async () => {
    await openNew("dbt", "jaffle");
    fireEvent.click(screen.getByTestId("dbt-preview"));
    fireEvent.change(await screen.findByTestId("dbt-warehouse-host"), {
      target: { value: "db.example" },
    });
    await save();
    await expectSetupOf("jaffle");
    const notice = screen.getByTestId("dbt-warehouses-created");
    const link = within(notice).getByRole("button", { name: "jaffle-analytics" });
    fireEvent.click(link);
    // The dbt source's step has the source chosen: leaving it asks first, as a row does.
    fireEvent.click(await screen.findByTestId("discard-changes-confirm"));
    await waitFor(() =>
      expect(screen.getByTestId("sources-split-title")).toHaveTextContent("jaffle-analytics"),
    );
    await expectSetupOf("jaffle-analytics");
    // The notice stays, for the next one, until it is closed.
    fireEvent.click(within(screen.getByTestId("dbt-warehouses-created")).getByLabelText("Dismiss"));
    expect(screen.queryByTestId("dbt-warehouses-created")).toBeNull();
  });

  it("are not mentioned when the dbt source created none", async () => {
    await openNew("dbt", "jaffle");
    await save();
    await expectSetupOf("jaffle");
    expect(screen.queryByTestId("dbt-warehouses-created")).toBeNull();
  });
});
