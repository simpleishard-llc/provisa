// Copyright (c) 2026 Kenneth Stott
// Canary: 17af9b62-1594-4d50-beb1-3591c04ab07a
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.

// REQ-2281: Context > Entities, a standard object management page. Asserted here: one line per
// entity with its description, owner and feeding domains; + Entity only for a steward; the detail
// panel opens from its deep link with the definition, the references grouped by domain and the
// count of references in domains the reader cannot read; a reader without the right edits nothing.

import { describe, it, expect, vi, beforeEach } from "vitest";
import { render, screen, within } from "../../../test-utils/render";
import userEvent from "@testing-library/user-event";
import type { EntityDetail, EntitySummary } from "../../../api/entities";
import { expectFilterFindsEveryCell } from "../../../test-utils/listFilter";

const auth = vi.hoisted(() => ({ capabilities: ["glossary_read"], role: { id: "analyst" } }));
vi.mock("../../../context/AuthContext", () => ({ useAuth: () => auth }));

const api = vi.hoisted(() => ({
  fetchEntities: vi.fn(),
  fetchEntity: vi.fn(),
  createEntity: vi.fn(),
  updateEntity: vi.fn(),
  addEntityAlias: vi.fn(),
  removeEntityAlias: vi.fn(),
  reverseEntityExclusion: vi.fn(),
  refreshEntity: vi.fn(),
}));
vi.mock("../../../api/entities", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../../../api/entities")>()),
  ...api,
}));

const listGlossaryTerms = vi.hoisted(() =>
  vi.fn(async () => [{ id: 7, name: "party", definition: "Someone we deal with" }]),
);
vi.mock("../../../api/glossary", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../../../api/glossary")>()),
  listGlossaryTerms,
}));

// REQ-2282: the text scanner's status line the page shows.
const textApi = vi.hoisted(() => ({
  fetchTextScanStatus: vi.fn(async () => ({
    line: "Text scan: nothing is tagged natural_language",
    items: [],
    can_scan: false,
  })),
}));
vi.mock("../../../api/entityText", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../../../api/entityText")>()),
  ...textApi,
}));

import { EntitiesPage } from "../EntitiesPage";

const PARTY: EntitySummary = {
  name: "party",
  term_id: 7,
  definition: "Someone we deal with",
  rules: ["trim", "lowercase"],
  disclosure: "count",
  survivorship: "preferred_source",
  fuzzy_threshold: null,
  owner: "steward@acme",
  created_at: "2026-11-30T10:00:00Z",
  sources: [{ domain_id: "crm", table_id: 1, table_name: "customers", column_name: "email" }],
  hidden_sources: 1,
  scan: { state: "built", refreshed_at: "2026-11-30 10:00:00", domains: ["crm"], error: null },
};

const detail = (canEdit: boolean): EntityDetail => ({
  ...PARTY,
  can_edit: canEdit,
  aliases: [{ alias: "noreply@x.com", canonical: null, negative: true, reason: "system" }],
  exclusions: [
    {
      id: 3,
      hub_key: "k1",
      reason: "another Bob",
      excluded_by: "steward@acme",
      reversed: false,
      reversal_reason: null,
      domain_id: null,
      hidden: true,
    },
  ],
});

beforeEach(() => {
  vi.clearAllMocks();
});

describe("EntitiesPage", () => {
  it("lists each entity with its description, owner and feeding domains", async () => {
    api.fetchEntities.mockResolvedValue({ can_create: false, entities: [PARTY] });
    render(<EntitiesPage />);
    const row = await screen.findByTestId("entity-row-party");
    expect(within(row).getByText("party")).toBeInTheDocument();
    expect(within(row).getByText("Someone we deal with")).toBeInTheDocument();
    expect(within(row).getByText("steward@acme")).toBeInTheDocument();
    expect(row.textContent).toContain("crm");
    // The feeding table in a domain the reader cannot read is counted, never named.
    expect(row.textContent).toContain("1");
    expect(screen.queryByTestId("entities-add")).not.toBeInTheDocument();
  });

  it("offers + Entity to a steward and creates one from a term", async () => {
    api.fetchEntities.mockResolvedValue({ can_create: true, entities: [] });
    api.createEntity.mockResolvedValue({ name: "party" });
    api.fetchEntity.mockResolvedValue(detail(true));
    render(<EntitiesPage />);
    await userEvent.click(await screen.findByTestId("entities-add"));
    expect(await screen.findByTestId("entity-form")).toBeInTheDocument();
    await userEvent.click(screen.getByTestId("entity-term"));
    await userEvent.click(await screen.findByRole("option", { name: "party", hidden: true }));
    await userEvent.click(screen.getByTestId("entity-submit"));
    expect(api.createEntity).toHaveBeenCalledWith({
      term_id: 7,
      rules: [],
      disclosure: "count",
      survivorship: "preferred_source",
      fuzzy_threshold: null,
    });
  });

  it("creates an entity with a fuzzy-matching threshold", async () => {
    api.fetchEntities.mockResolvedValue({ can_create: true, entities: [] });
    api.createEntity.mockResolvedValue({ name: "party" });
    api.fetchEntity.mockResolvedValue(detail(true));
    render(<EntitiesPage />);
    await userEvent.click(await screen.findByTestId("entities-add"));
    await userEvent.click(await screen.findByTestId("entity-term"));
    await userEvent.click(await screen.findByRole("option", { name: "party", hidden: true }));
    await userEvent.type(screen.getByTestId("entity-fuzzy-threshold"), "0.85");
    await userEvent.click(screen.getByTestId("entity-submit"));
    expect(api.createEntity).toHaveBeenCalledWith(
      expect.objectContaining({ term_id: 7, fuzzy_threshold: 0.85 }),
    );
  });

  it("shows the threshold and lets a steward turn fuzzy matching off", async () => {
    api.fetchEntities.mockResolvedValue({ can_create: true, entities: [PARTY] });
    api.fetchEntity.mockResolvedValue({ ...detail(true), fuzzy_threshold: 0.9 });
    api.updateEntity.mockResolvedValue({ name: "party" });
    render(<EntitiesPage />, { initialEntries: ["/context/entities?entity=party"] });
    const panel = await screen.findByTestId("entity-detail-party");
    expect(within(panel).getByTestId("entity-read-party").textContent).toContain("0.9");
    await userEvent.click(screen.getByTestId("entity-edit-party"));
    const field = await screen.findByTestId("entity-fuzzy-threshold");
    expect(field).toHaveValue("0.9");
    await userEvent.clear(field);
    await userEvent.click(screen.getByTestId("entity-edit-submit"));
    expect(api.updateEntity).toHaveBeenCalledWith(
      "party",
      expect.objectContaining({ fuzzy_threshold: null }),
    );
  });

  it("opens the detail panel from its deep link with references grouped by domain", async () => {
    api.fetchEntities.mockResolvedValue({ can_create: false, entities: [PARTY] });
    api.fetchEntity.mockResolvedValue(detail(false));
    render(<EntitiesPage />, { initialEntries: ["/context/entities?entity=party"] });
    const panel = await screen.findByTestId("entity-detail-party");
    expect(api.fetchEntity).toHaveBeenCalledWith("party");
    expect(within(panel).getByTestId("entity-references-crm").textContent).toContain(
      "customers.email",
    );
    expect(within(panel).getByTestId("entity-hidden-references")).toBeInTheDocument();
    expect(within(panel).getByTestId("entity-aliases").textContent).toContain("noreply@x.com");
    // A reader who is not the entity's steward edits nothing.
    expect(within(panel).queryByTestId("entity-edit-party")).not.toBeInTheDocument();
    expect(within(panel).queryByTestId("entity-reverse-3")).not.toBeInTheDocument();
    expect(within(panel).queryByTestId("entity-alias-form")).not.toBeInTheDocument();
  });

  it("lets a steward reverse an exclusion only with a reason", async () => {
    api.fetchEntities.mockResolvedValue({ can_create: true, entities: [PARTY] });
    api.fetchEntity.mockResolvedValue(detail(true));
    api.reverseEntityExclusion.mockResolvedValue({ id: 3 });
    render(<EntitiesPage />, { initialEntries: ["/context/entities?entity=party"] });
    await userEvent.click(await screen.findByTestId("entity-reverse-3"));
    const form = await screen.findByTestId("entity-reverse-form");
    await userEvent.click(within(form).getByTestId("entity-reverse-submit"));
    expect(api.reverseEntityExclusion).not.toHaveBeenCalled();
    await userEvent.type(within(form).getByRole("textbox"), "same Bob");
    await userEvent.click(within(form).getByTestId("entity-reverse-submit"));
    expect(api.reverseEntityExclusion).toHaveBeenCalledWith(3, "same Bob");
  });

  it("shows each entity's scan status in the list", async () => {
    const failed = {
      ...PARTY,
      name: "vessel",
      scan: { state: "failed", refreshed_at: "2026-11-30 11:00:00", domains: [], error: "boom" },
    } satisfies EntitySummary;
    api.fetchEntities.mockResolvedValue({ can_create: false, entities: [PARTY, failed] });
    render(<EntitiesPage />);
    const built = await screen.findByTestId("entity-scan-party");
    expect(built.textContent).toContain("Built");
    expect(built.textContent).toContain("2026-11-30 10:00:00");
    expect((await screen.findByTestId("entity-scan-vessel")).textContent).toContain("Failed");
  });

  it("lets a steward refresh an entity from its panel", async () => {
    api.fetchEntities.mockResolvedValue({ can_create: true, entities: [PARTY] });
    api.fetchEntity.mockResolvedValue(detail(true));
    api.refreshEntity.mockResolvedValue({ name: "party", schema_rebuilt: false, scan: PARTY.scan });
    render(<EntitiesPage />, { initialEntries: ["/context/entities?entity=party"] });
    await userEvent.click(await screen.findByTestId("entity-refresh-party"));
    expect(api.refreshEntity).toHaveBeenCalledWith("party");
  });

  it("finds each entity by every text its row shows", async () => {
    const vessel = {
      ...PARTY,
      name: "vessel",
      definition: "A ship we charter",
      owner: "fleet@acme",
      sources: [
        { domain_id: "ops", table_id: 4, table_name: "ships", column_name: "imo" },
        { domain_id: "trade", table_id: 5, table_name: "voyages", column_name: "imo" },
      ],
      hidden_sources: 0,
      scan: { state: "failed", refreshed_at: "2026-11-29 08:15:00", domains: [], error: "boom" },
    } satisfies EntitySummary;
    api.fetchEntities.mockResolvedValue({ can_create: false, entities: [PARTY, vessel] });
    render(<EntitiesPage />);
    await screen.findByTestId("entity-row-vessel");
    await expectFilterFindsEveryCell(screen.getByTestId("entities-filter"), () =>
      screen.getByTestId("entities-table"),
    );
  });

  it("offers most-recent survivorship", async () => {
    api.fetchEntities.mockResolvedValue({ can_create: true, entities: [] });
    render(<EntitiesPage />);
    await userEvent.click(await screen.findByTestId("entities-add"));
    await userEvent.click(await screen.findByTestId("entity-survivorship"));
    expect(
      await screen.findByRole("option", { name: "The value dated last", hidden: true }),
    ).toBeInTheDocument();
  });
});
