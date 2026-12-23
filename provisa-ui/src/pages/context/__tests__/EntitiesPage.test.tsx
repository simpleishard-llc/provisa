// Copyright (c) 2026 Kenneth Stott
// Canary: 17af9b62-1594-4d50-beb1-3591c04ab07a
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.

// REQ-2281 (amended 2026-12-03): Context > Entities. Asserted here: the three tabs (Entities, Map,
// Settings; rule 11 retires Relationship types and Review) in the URL; one line per entity with its description, owner and
// feeding domains; no + Entity, and an empty list pointing to the Ontology page; the detail panel
// opens from its deep link with its term (linked), its groundings and roles, its canonical setting
// in order, its normalization, its references by domain with the count of those the reader cannot
// read, and its edges as a read-only list linking to their relationships; a reader without the
// right edits nothing; a steward edits the rules, the canonical setting and the grounding roles.
// The panel's Edit and Refresh are borderless icon buttons named for what they do; its body is in
// the Overview, Sources, Matching and References tabs, the tab named in the address (?section=).

import { describe, it, expect, vi, beforeEach } from "vitest";
import { act, render, screen, waitFor, within } from "../../../test-utils/render";
import userEvent from "@testing-library/user-event";
import type { EntityDetail, EntitySummary } from "../../../api/entities";
import type { StatingRelationship } from "../../../api/entityGraph";
import { expectFilterFindsEveryCell } from "../../../test-utils/listFilter";
import { grounding } from "../../../test-utils/termGrounding";

const auth = vi.hoisted(() => ({ capabilities: ["glossary_read"], role: { id: "analyst" } }));
vi.mock("../../../context/AuthContext", () => ({ useAuth: () => auth }));
// REQ-2281 (amended 2026-12-04): the navbar Domains filter; unnarrowed unless a case sets it.
vi.mock("../../../context/DomainFilterContext", async () => ({
  useDomainFilter: (await import("../../../test-utils/navDomains")).useNavDomainFilter,
}));
import { navDomains } from "../../../test-utils/navDomains";

const api = vi.hoisted(() => ({
  fetchEntities: vi.fn(),
  fetchEntity: vi.fn(),
  fetchEntityReferences: vi.fn(),
  fetchGoldenRecords: vi.fn(),
  updateEntity: vi.fn(),
  confirmGroundingRole: vi.fn(),
  withdrawGroundingRole: vi.fn(),
  addEntityAlias: vi.fn(),
  removeEntityAlias: vi.fn(),
  reverseEntityExclusion: vi.fn(),
  refreshEntity: vi.fn(),
}));
vi.mock("../../../api/entities", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../../../api/entities")>()),
  ...api,
}));

const toast = vi.hoisted(() => ({ notifySuccess: vi.fn() }));
vi.mock("../../../lib/notifySuccess", () => toast);

const graphApi = vi.hoisted(() => ({ fetchStatingRelationships: vi.fn() }));
vi.mock("../../../api/entityGraph", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../../../api/entityGraph")>()),
  ...graphApi,
}));

// REQ-2282: the text scanner's status line and setting the Settings tab shows.
const textApi = vi.hoisted(() => ({
  fetchTextScanStatus: vi.fn(async () => ({
    line: "Text scan: nothing is tagged natural_language",
    items: [],
    can_scan: false,
  })),
  fetchTextScanSettings: vi.fn(async () => ({
    types: [{ type: "ORG", entity: null, handling: "ignore" }],
    placement: "server",
    budget: 200,
    entities: ["party"],
    can_edit: false,
  })),
}));
vi.mock("../../../api/entityText", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../../../api/entityText")>()),
  ...textApi,
}));

// REQ-2281 (amended 2026-12-03): the map tab draws the ontology graph flipped (EntityMap), stood in
// for here by what it is opened on.
vi.mock(
  "../../../components/graph3d/OntologyGraph",
  () => import("../../../test-utils/entityMapStub"),
);

// The instance graph's own reads are EntityMapTab.test's: no hub is served here.
vi.mock("../../../api/entityInstances", () => import("../../../test-utils/entityMapStub"));

import { EntitiesPage } from "../EntitiesPage";

const SCAN = {
  state: "built" as const,
  refreshed_at: "2026-11-30 10:00:00",
  built_at: "2026-11-30 10:00:00",
  domains: ["crm"],
  error: null,
};

const PARTY: EntitySummary = {
  name: "party",
  term_id: 7,
  hub_table_id: -1007,
  kind: "resolved",
  definition: "Someone we deal with",
  normalization: {},
  canonical: [],
  closed: false,
  disclosure: "count",
  survivorship: "most_complete",
  fuzzy_threshold: null,
  name_frequency_threshold: null,
  blocking_keys: null,
  block_size_limit: 1000,
  owner: "steward@acme",
  created_at: "2026-11-30T10:00:00Z",
  domains: ["crm"],
  sources: [
    {
      domain_id: "crm",
      table_id: 1,
      table_name: "customers",
      column_name: "email",
      term_id: 7,
      role: "identifier",
      key_space: "email_address",
      survivorship: null,
      separator: null,
    },
  ],
  hidden_sources: 1,
  scan: SCAN,
};

const EMAIL = grounding({});
const NAME = grounding({
  column_name: "full_name",
  role: "name",
  key_space: null,
  suggested: { role: "name", key_space: null },
});
const PENDING = grounding({
  table_id: 2,
  table_name: "accounts",
  domain_id: "billing",
  column_name: "holder",
  role: null,
  key_space: null,
  suggested: { role: "name", key_space: null },
  source: false,
  not_a_source: "role_unconfirmed",
});

const detail = (canEdit: boolean): EntityDetail => ({
  ...PARTY,
  canonical: [
    { table_id: 1, column_name: "full_name" },
    { table_id: 1, column_name: "email" },
  ],
  can_edit: canEdit,
  // REQ-2281 (amended 2026-12-07): derived from the term, never a grounding's role.
  attributes: [
    {
      attribute: "nickname",
      survivorship: "most_complete",
      columns: [
        {
          domain_id: "crm",
          table_id: 1,
          table_name: "customers",
          column_name: "nick",
          alias: null,
          column_alias: null,
          term_id: 7,
        },
      ],
      hidden_columns: 0,
    },
  ],
  groundings: [EMAIL, NAME, PENDING],
  hidden_groundings: 1,
  kinds: [{ id: "email_address", label: "Email address", numeric: false }],
  aliases: [{ alias: "noreply@x.com", canonical: null, negative: true, reason: "system" }],
  alias_lists: [],
  crosswalks: [],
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

const UNALIASED = { alias: null, column_alias: null };
const STAFF: StatingRelationship = {
  id: "rel-9",
  relationship_id: "rel-9",
  table_id: 21,
  table_name: "staff",
  domain_id: "hr",
  source_column: "employer_id",
  target_table_id: 20,
  target_table_name: "companies",
  target_column: "id",
  alias: null,
  column_alias: null,
  target_alias: "employers",
  target_column_alias: null,
  edge_type: "EMPLOYS",
  from_entity: "company",
  to_entity: "party",
  hierarchical: false,
  term_edge_type: "RELATED_TO",
  origin: "term_edge",
  row_entity: "party",
  end_entity: "company",
};

beforeEach(() => {
  vi.clearAllMocks();
  api.fetchGoldenRecords.mockResolvedValue({ views: [], hidden_count: 0, domains: [] });
  // An expander opened in one test is remembered (collapsibleState): each test starts as never opened.
  localStorage.clear();
  auth.capabilities = ["glossary_read"];
  navDomains.reset();
  api.fetchEntityReferences.mockResolvedValue({
    references: {
      crm: {
        customers: {
          email: [
            {
              raw_value: "bob@x.com",
              hub_key: "k1",
              score: 1,
              rung: "identifier",
              rung_key_space: "email_address",
            },
          ],
        },
      },
    },
    names: { crm: { customers: { email: UNALIASED } } },
    hidden_count: 2,
  });
  graphApi.fetchStatingRelationships.mockResolvedValue({ relationships: [STAFF], hidden_count: 0 });
});

describe("EntitiesPage", () => {
  it("lists the entities of the navbar's domains, and every entity once it is cleared", async () => {
    // An entity is in its class term's domains; a whole-org term's entity is in every domain.
    const ORDER: EntitySummary = { ...PARTY, name: "order", term_id: 8, domains: ["sales"] };
    const PLACE: EntitySummary = { ...PARTY, name: "place", term_id: 9, domains: ["*"] };
    api.fetchEntities.mockResolvedValue({ can_create: true, entities: [PARTY, ORDER, PLACE] });
    navDomains.set(["crm", "sales"], ["sales"]);
    render(<EntitiesPage />);
    expect(await screen.findByTestId("entity-row-order")).toBeInTheDocument();
    expect(screen.getByTestId("entity-row-place")).toBeInTheDocument();
    expect(screen.queryByTestId("entity-row-party")).not.toBeInTheDocument();
    act(() => navDomains.set(["crm", "sales"], []));
    await waitFor(() => expect(screen.getByTestId("entity-row-party")).toBeInTheDocument());
    expect(screen.getByTestId("entity-row-order")).toBeInTheDocument();
  });

  it("lists each entity with its description, owner and feeding domains, and has no + Entity", async () => {
    api.fetchEntities.mockResolvedValue({ can_create: true, entities: [PARTY] });
    render(<EntitiesPage />);
    const row = await screen.findByTestId("entity-row-party");
    expect(within(row).getByText("party")).toBeInTheDocument();
    expect(within(row).getByText("Someone we deal with")).toBeInTheDocument();
    expect(within(row).getByText("steward@acme")).toBeInTheDocument();
    expect(row.textContent).toContain("crm");
    // The feeding table in a domain the reader cannot read is counted, never named.
    expect(row.textContent).toContain("1");
    // An entity is made from its term on the Ontology page, never here.
    expect(screen.queryByTestId("entities-add")).not.toBeInTheDocument();
  });

  it("points an empty list to making an entity from a term on the Ontology page", async () => {
    api.fetchEntities.mockResolvedValue({ can_create: true, entities: [] });
    render(<EntitiesPage />);
    const empty = await screen.findByTestId("entities-empty");
    expect(empty.textContent).toContain("No entities yet.");
    expect(within(empty).getByTestId("entities-empty-ontology")).toHaveAttribute(
      "href",
      "/context/ontology",
    );
  });

  it("has the Entities, Map, Alias review and Settings tabs, the tab in the URL", async () => {
    api.fetchEntities.mockResolvedValue({ can_create: false, entities: [PARTY] });
    render(<EntitiesPage />, { initialEntries: ["/context/entities?tab=settings"] });
    const tabs = screen.getByTestId("entities-tabs");
    expect(
      within(tabs)
        .getAllByRole("tab")
        .map((t) => t.dataset.testid?.replace("entities-tab-", "")),
    ).toEqual(["entities", "map", "aliases", "settings"]);
    // REQ-2281 rule 11: the Relationship types and Review tabs, and their thresholds, are retired.
    expect(await screen.findByTestId("text-scan-settings")).toBeInTheDocument();
    expect(screen.getByTestId("text-scan-status")).toBeInTheDocument();
    expect(screen.queryByTestId("entity-thresholds-auto")).toBeNull();
    expect(screen.queryByTestId("entities-table")).toBeNull();
    await userEvent.click(screen.getByTestId("entities-tab-entities"));
    expect(await screen.findByTestId("entity-row-party")).toBeInTheDocument();
  });

  it("has a map tab opened on the entity the address names, every entity otherwise", async () => {
    api.fetchEntities.mockResolvedValue({ can_create: false, entities: [PARTY] });
    render(<EntitiesPage />, { initialEntries: ["/context/entities?tab=map&focus=party"] });
    expect(await screen.findByTestId("entity-map-stub")).toHaveTextContent("party");
    expect(screen.queryByTestId("entities-table")).toBeNull();
    await userEvent.click(screen.getByTestId("entities-tab-entities"));
    expect(await screen.findByTestId("entity-row-party")).toBeInTheDocument();
    await userEvent.click(screen.getByTestId("entities-tab-map"));
    expect(await screen.findByTestId("entity-map-stub")).toHaveTextContent("party");
  });

  it("lists a column set Not a source as withdrawn, apart from an undecided one", async () => {
    // REQ-2281 (amended 2026-12-08, NOT A SOURCE IS KEPT).
    const WITHDRAWN = grounding({
      table_id: 2,
      table_name: "accounts",
      domain_id: "billing",
      column_name: "note",
      role: null,
      key_space: null,
      suggested: { role: "name", key_space: null },
      source: false,
      not_a_source: "withdrawn",
    });
    api.fetchEntities.mockResolvedValue({ can_create: false, entities: [PARTY] });
    api.fetchEntity.mockResolvedValue({
      ...detail(false),
      groundings: [EMAIL, NAME, PENDING, WITHDRAWN],
    });
    render(<EntitiesPage />, { initialEntries: ["/context/entities?entity=party"] });
    const panel = await screen.findByTestId("entity-detail-party");
    await userEvent.click(within(panel).getByTestId("entity-tab-sources"));
    const roles = within(panel).getByTestId("entity-groundings");
    await userEvent.click(within(roles).getByTestId("entity-not-a-source-toggle"));
    expect(within(roles).getByTestId("entity-grounding-2.note").textContent).toContain(
      "Not a source: withdrawn",
    );
    expect(within(roles).getByTestId("entity-grounding-2.holder").textContent).toContain(
      "role unconfirmed",
    );
  });

  it("lists sources first and keeps every Not a source grounding behind one closed expander", async () => {
    // Maintainer request 2026-12-08: sources first; Not a source groundings behind "Not a source (n)".
    const WITHDRAWN = grounding({
      table_id: 2,
      table_name: "accounts",
      domain_id: "billing",
      column_name: "note",
      role: null,
      key_space: null,
      suggested: null,
      source: false,
      not_a_source: "withdrawn",
    });
    const FK = grounding({
      table_id: 3,
      table_name: "orders",
      domain_id: "sales",
      column_name: "customer_id",
      role: null,
      key_space: null,
      suggested: null,
      source: false,
      not_a_source: "foreign_key",
      references: {
        entity: "party",
        relationship: "placed_by",
        table_name: "customers",
        column_name: "id",
        alias: null,
        column_alias: null,
        table_id: 1,
      },
    });
    api.fetchEntities.mockResolvedValue({ can_create: false, entities: [PARTY] });
    api.fetchEntity.mockResolvedValue({
      ...detail(false),
      groundings: [PENDING, EMAIL, WITHDRAWN, FK, NAME],
    });
    render(<EntitiesPage />, { initialEntries: ["/context/entities?entity=party"] });
    const panel = await screen.findByTestId("entity-detail-party");
    await userEvent.click(within(panel).getByTestId("entity-tab-sources"));
    const roles = within(panel).getByTestId("entity-groundings");
    const shown = () =>
      [...roles.querySelectorAll("[data-testid^='entity-grounding-']")].map((li) =>
        li.getAttribute("data-testid")?.replace("entity-grounding-", ""),
      );
    // REQ-2281 (amended 2026-12-10): a foreign key is listed under Referenced by instead.
    const SOURCES = ["1.email", "1.full_name"];
    expect(shown()).toEqual(SOURCES);
    expect(within(panel).getByTestId("entity-referenced-by-3.customer_id")).toBeInTheDocument();
    const toggle = within(roles).getByTestId("entity-not-a-source-toggle");
    expect(toggle.textContent).toContain("Not a source (2)");
    await userEvent.click(toggle);
    expect(shown()).toEqual([...SOURCES, "2.holder", "2.note"]);
  });

  it("draws no Not a source expander when every grounding is a source", async () => {
    api.fetchEntities.mockResolvedValue({ can_create: false, entities: [PARTY] });
    api.fetchEntity.mockResolvedValue({ ...detail(false), groundings: [EMAIL, NAME] });
    render(<EntitiesPage />, { initialEntries: ["/context/entities?entity=party"] });
    const panel = await screen.findByTestId("entity-detail-party");
    await userEvent.click(within(panel).getByTestId("entity-tab-sources"));
    const roles = within(panel).getByTestId("entity-groundings");
    expect(within(roles).getByTestId("entity-grounding-1.email")).toBeInTheDocument();
    expect(within(roles).queryByTestId("entity-not-a-source-toggle")).toBeNull();
  });

  it("opens the panel from its deep link with the term, groundings, canonical setting and references", async () => {
    api.fetchEntities.mockResolvedValue({ can_create: false, entities: [PARTY] });
    api.fetchEntity.mockResolvedValue(detail(false));
    render(<EntitiesPage />, { initialEntries: ["/context/entities?entity=party"] });
    const panel = await screen.findByTestId("entity-detail-party");
    expect(api.fetchEntity).toHaveBeenCalledWith("party");
    expect(within(panel).getByTestId("entity-term-party")).toHaveAttribute(
      "href",
      "/context/ontology?term=7",
    );
    // A reader who is not the entity's steward edits nothing.
    expect(within(panel).queryByTestId("entity-edit-party")).not.toBeInTheDocument();
    await userEvent.click(within(panel).getByTestId("entity-tab-sources"));
    const roles = within(panel).getByTestId("entity-groundings");
    expect(within(roles).getByTestId("entity-grounding-1.email").textContent).toContain(
      "Identifier",
    );
    expect(within(roles).getByTestId("entity-grounding-1.full_name").textContent).toContain("Name");
    await userEvent.click(within(roles).getByTestId("entity-not-a-source-toggle"));
    expect(within(roles).getByTestId("entity-grounding-2.holder").textContent).toContain(
      "Not a source",
    );
    expect(within(roles).getByTestId("entity-hidden-groundings")).toBeInTheDocument();
    const canonical = within(panel).getByTestId("entity-canonical-list");
    expect([...canonical.querySelectorAll("li")].map((li) => li.textContent)).toEqual([
      "crm.customers.full_name",
      "crm.customers.email",
    ]);
    await userEvent.click(within(panel).getByTestId("entity-tab-matching"));
    expect(within(panel).getByTestId("entity-normalization").textContent).toContain(
      "email_address",
    );
    expect(within(panel).getByTestId("entity-aliases").textContent).toContain("noreply@x.com");
    expect(within(panel).getByTestId("entity-exclusions")).toBeInTheDocument();
    expect(within(panel).queryByTestId("entity-reverse-3")).not.toBeInTheDocument();
    expect(within(panel).queryByTestId("entity-alias-form")).not.toBeInTheDocument();
    await userEvent.click(within(panel).getByTestId("entity-tab-references"));
    expect((await within(panel).findByTestId("entity-references-crm")).textContent).toContain(
      "customers.email",
    );
    expect(within(panel).getByTestId("entity-hidden-references")).toBeInTheDocument();
  });

  it("shows each column's links by the rung that resolved them, an identifier apart from a name", async () => {
    // REQ-2281 (amended 2026-12-04): both links score 1, yet one was resolved by an email and the
    // other by an equal name; the rung tells them apart.
    api.fetchEntities.mockResolvedValue({ can_create: false, entities: [PARTY] });
    api.fetchEntity.mockResolvedValue(detail(false));
    api.fetchEntityReferences.mockResolvedValue({
      references: {
        crm: {
          customers: {
            email: [
              {
                raw_value: "a@x.com",
                hub_key: "k1",
                score: 1,
                rung: "identifier",
                rung_key_space: "email_address",
              },
              {
                raw_value: "b@x.com",
                hub_key: "k2",
                score: 1,
                rung: "identifier",
                rung_key_space: "email_address",
              },
            ],
            full_name: [
              { raw_value: "Bob", hub_key: "k1", score: 1, rung: "name", rung_key_space: null },
              {
                raw_value: "Bobb",
                hub_key: "k3",
                score: 0.8,
                rung: "probabilistic",
                rung_key_space: null,
              },
            ],
          },
        },
      },
      names: { crm: { customers: { email: UNALIASED, full_name: UNALIASED } } },
      hidden_count: 0,
    });
    render(<EntitiesPage />, {
      initialEntries: ["/context/entities?entity=party&section=references"],
    });
    const panel = await screen.findByTestId("entity-detail-party");
    const email = await within(panel).findByTestId("entity-reference-rungs-crm.customers.email");
    expect(email.textContent).toBe("Identifier email_address: 2");
    const name = within(panel).getByTestId("entity-reference-rungs-crm.customers.full_name");
    expect([...name.querySelectorAll(".mantine-Badge-root")].map((b) => b.textContent)).toEqual([
      "Name match: 1",
      "Probabilistic match: 1",
    ]);
  });

  it("shows Edit and Refresh as borderless icon buttons named for what they do", async () => {
    api.fetchEntities.mockResolvedValue({ can_create: true, entities: [PARTY] });
    api.fetchEntity.mockResolvedValue(detail(true));
    render(<EntitiesPage />, { initialEntries: ["/context/entities?entity=party"] });
    await screen.findByTestId("entity-detail-party");
    // In the panel's head, beside the entity's name.
    const edit = screen.getByRole("button", { name: "Edit" });
    const refresh = screen.getByRole("button", { name: "Refresh" });
    expect(edit).toHaveAttribute("data-testid", "entity-edit-party");
    expect(refresh).toHaveAttribute("data-testid", "entity-refresh-party");
    for (const icon of [edit, refresh]) {
      // An icon, no word.
      expect(icon.querySelector("svg")).not.toBeNull();
      expect(icon.textContent).toBe("");
      expect(icon).toHaveAttribute("data-variant", "subtle");
    }
  });

  it("puts each section on its tab, Overview first", async () => {
    api.fetchEntities.mockResolvedValue({ can_create: true, entities: [PARTY] });
    api.fetchEntity.mockResolvedValue(detail(true));
    render(<EntitiesPage />, { initialEntries: ["/context/entities?entity=party"] });
    const panel = await screen.findByTestId("entity-detail-party");
    const tabs = within(panel).getAllByRole("tab");
    expect(tabs.map((tab) => tab.textContent)).toEqual([
      "Overview",
      "Sources",
      "Matching",
      "References",
    ]);
    expect(within(panel).getByTestId("entity-tab-overview")).toHaveAttribute(
      "aria-selected",
      "true",
    );
    const sectionsOf: Record<string, string[]> = {
      overview: ["entity-read-party", "entity-defined", "entity-scan-detail-party"],
      sources: ["entity-groundings", "entity-canonical"],
      matching: [
        "entity-normalization",
        "entity-aliases-section",
        "entity-matching-party",
        "entity-exclusions-section",
      ],
      references: ["entity-references", "entity-edges"],
    };
    const every = Object.values(sectionsOf).flat();
    for (const [tab, ids] of Object.entries(sectionsOf)) {
      await userEvent.click(within(panel).getByTestId(`entity-tab-${tab}`));
      for (const id of every)
        if (ids.includes(id)) expect(await within(panel).findByTestId(id)).toBeInTheDocument();
        else expect(within(panel).queryByTestId(id)).toBeNull();
    }
    const overview = () => within(panel).getByTestId("entity-tab-overview");
    await userEvent.click(overview());
    const read = await within(panel).findByTestId("entity-read-party");
    for (const label of ["Definition", "Owner", "Closed"])
      expect(read.textContent).toContain(label);
    expect(read.textContent).not.toContain("Fuzzy-match threshold");
    await userEvent.click(within(panel).getByTestId("entity-tab-matching"));
    const matching = within(panel).getByTestId("entity-matching-party");
    for (const label of [
      "Fuzzy-match threshold",
      "Common-name threshold",
      "Blocking keys",
      "Block size limit",
    ])
      expect(matching.textContent).toContain(label);
  });

  it("opens the tab the address names", async () => {
    api.fetchEntities.mockResolvedValue({ can_create: true, entities: [PARTY] });
    api.fetchEntity.mockResolvedValue(detail(true));
    render(<EntitiesPage />, {
      initialEntries: ["/context/entities?entity=party&section=matching"],
    });
    const panel = await screen.findByTestId("entity-detail-party");
    expect(within(panel).getByTestId("entity-tab-matching")).toHaveAttribute(
      "aria-selected",
      "true",
    );
    expect(within(panel).getByTestId("entity-normalization")).toBeInTheDocument();
    expect(within(panel).queryByTestId("entity-read-party")).toBeNull();
  });

  it("lists the entity's edges read only, each linking to its relationship", async () => {
    api.fetchEntities.mockResolvedValue({ can_create: false, entities: [PARTY] });
    api.fetchEntity.mockResolvedValue(detail(true));
    // The relationship links for a reader who opens the Relationships page.
    auth.capabilities = ["glossary_read", "create_relationship"];
    render(<EntitiesPage />, {
      initialEntries: ["/context/entities?entity=party&section=references"],
    });
    const edge = await screen.findByTestId("entity-edge-rel-9");
    expect(edge.textContent).toContain("EMPLOYS");
    // Each end by the name SQL serves it by: staff has no alias, companies is served as employers.
    expect(edge.textContent).toContain("hr.staff.employer_id → employers.id");
    expect(within(edge).getByTestId("entity-edge-relationship-rel-9")).toHaveAttribute(
      "href",
      "/relationships?relationship=rel-9",
    );
    expect(within(screen.getByTestId("entity-edges")).queryByRole("button")).toBeNull();
  });

  it("lets a steward turn fuzzy matching off and keep the canonical setting in order", async () => {
    api.fetchEntities.mockResolvedValue({ can_create: true, entities: [PARTY] });
    api.fetchEntity.mockResolvedValue({ ...detail(true), fuzzy_threshold: 0.9 });
    api.updateEntity.mockResolvedValue({ name: "party" });
    render(<EntitiesPage />, { initialEntries: ["/context/entities?entity=party"] });
    const panel = await screen.findByTestId("entity-detail-party");
    await userEvent.click(within(panel).getByTestId("entity-tab-matching"));
    expect(within(panel).getByTestId("entity-matching-party").textContent).toContain("0.9");
    await userEvent.click(screen.getByTestId("entity-edit-party"));
    const field = await screen.findByTestId("entity-fuzzy-threshold");
    expect(field).toHaveValue("0.9");
    await userEvent.clear(field);
    await userEvent.click(screen.getByTestId("entity-edit-submit"));
    expect(api.updateEntity).toHaveBeenCalledWith("party", {
      normalization: {
        name: ["trim", "fold_name"],
        identifier: { email_address: ["trim", "lowercase"] },
      },
      disclosure: "count",
      survivorship: "most_complete",
      fuzzy_threshold: null,
      name_frequency_threshold: null,
      blocking_keys: null,
      block_size_limit: 1000,
      canonical: [
        { table_id: 1, column_name: "full_name" },
        { table_id: 1, column_name: "email" },
      ],
      closed: false,
      attribute_survivorship: { nickname: "most_complete" },
      alias_lists: [],
      crosswalks: [],
    });
    // No role was changed.
    expect(api.confirmGroundingRole).not.toHaveBeenCalled();
    expect(api.withdrawGroundingRole).not.toHaveBeenCalled();
  });

  it("lists the attributes derived from the term and saves a steward's rule for one (REQ-2281)", async () => {
    api.fetchEntities.mockResolvedValue({ can_create: true, entities: [PARTY] });
    api.fetchEntity.mockResolvedValue(detail(true));
    api.updateEntity.mockResolvedValue({ name: "party" });
    const user = userEvent.setup();
    render(<EntitiesPage />, { initialEntries: ["/context/entities?entity=party"] });
    const panel = await screen.findByTestId("entity-detail-party");
    await user.click(within(panel).getByTestId("entity-tab-sources"));
    const listed = within(panel).getByTestId("entity-attribute-nickname");
    expect(listed.textContent).toContain("customers.nick");
    await user.click(screen.getByTestId("entity-edit-party"));
    const rule = await screen.findByTestId("entity-edit-attribute-survivorship-nickname");
    await user.click(rule);
    const listbox = document.getElementById(rule.getAttribute("aria-controls") ?? "");
    expect(listbox).not.toBeNull();
    await user.click(within(listbox as HTMLElement).getAllByRole("option", { hidden: true })[1]);
    await user.click(screen.getByTestId("entity-edit-submit"));
    expect(api.updateEntity).toHaveBeenLastCalledWith(
      "party",
      expect.objectContaining({ attribute_survivorship: { nickname: "most_recent" } }),
    );
  });

  it("shows the common-name threshold and lets a steward set and clear it (REQ-2372)", async () => {
    api.fetchEntities.mockResolvedValue({ can_create: true, entities: [PARTY] });
    api.fetchEntity.mockResolvedValue({ ...detail(true), name_frequency_threshold: 0.02 });
    api.updateEntity.mockResolvedValue({ name: "party" });
    render(<EntitiesPage />, { initialEntries: ["/context/entities?entity=party"] });
    const panel = await screen.findByTestId("entity-detail-party");
    await userEvent.click(within(panel).getByTestId("entity-tab-matching"));
    const read = within(panel).getByTestId("entity-matching-party");
    expect(read.textContent).toContain("Common-name threshold");
    expect(read.textContent).toContain("0.02");
    await userEvent.click(screen.getByTestId("entity-edit-party"));
    const field = await screen.findByTestId("entity-name-frequency-threshold");
    expect(field).toHaveValue("0.02");
    await userEvent.clear(field);
    await userEvent.type(field, "0.005");
    await userEvent.click(screen.getByTestId("entity-edit-submit"));
    expect(api.updateEntity).toHaveBeenLastCalledWith(
      "party",
      expect.objectContaining({ name_frequency_threshold: 0.005, fuzzy_threshold: null }),
    );
    await userEvent.click(await screen.findByTestId("entity-edit-party"));
    const again = await screen.findByTestId("entity-name-frequency-threshold");
    await userEvent.clear(again);
    await userEvent.click(screen.getByTestId("entity-edit-submit"));
    // Blank lets every equal name merge.
    expect(api.updateEntity).toHaveBeenLastCalledWith(
      "party",
      expect.objectContaining({ name_frequency_threshold: null }),
    );
  });

  it("shows the blocking keys and block size limit and lets a steward set them (REQ-2374)", async () => {
    api.fetchEntities.mockResolvedValue({ can_create: true, entities: [PARTY] });
    api.fetchEntity.mockResolvedValue({
      ...detail(true),
      blocking_keys: ["prefix:4"],
      block_size_limit: 500,
    });
    api.updateEntity.mockResolvedValue({ name: "party" });
    render(<EntitiesPage />, { initialEntries: ["/context/entities?entity=party"] });
    const panel = await screen.findByTestId("entity-detail-party");
    await userEvent.click(within(panel).getByTestId("entity-tab-matching"));
    const read = within(panel).getByTestId("entity-matching-party");
    expect(read.textContent).toContain("Blocking keys");
    expect(read.textContent).toContain("First 4 characters");
    expect(read.textContent).toContain("500");
    await userEvent.click(screen.getByTestId("entity-edit-party"));
    const limit = await screen.findByTestId("entity-block-size-limit");
    expect(limit).toHaveValue("500");
    await userEvent.clear(limit);
    await userEvent.type(limit, "250");
    await userEvent.click(screen.getByRole("combobox", { name: "Blocking keys" }));
    // An identifier kind's prefix is offered for each identifier grounding's kind.
    expect(
      screen.getByRole("option", { name: "First 4 characters of email_address", hidden: true }),
    ).toBeInTheDocument();
    await userEvent.click(screen.getByRole("option", { name: "First word", hidden: true }));
    await userEvent.click(screen.getByTestId("entity-edit-submit"));
    expect(api.updateEntity).toHaveBeenLastCalledWith(
      "party",
      expect.objectContaining({
        blocking_keys: ["prefix:4", "first_token"],
        block_size_limit: 250,
      }),
    );
  });

  it("blocks by the roles' defaults when no key is picked (REQ-2374)", async () => {
    api.fetchEntities.mockResolvedValue({ can_create: true, entities: [PARTY] });
    api.fetchEntity.mockResolvedValue(detail(true));
    render(<EntitiesPage />, { initialEntries: ["/context/entities?entity=party"] });
    const panel = await screen.findByTestId("entity-detail-party");
    await userEvent.click(within(panel).getByTestId("entity-tab-matching"));
    expect(within(panel).getByTestId("entity-matching-party").textContent).toContain(
      "Phonetic key and first word",
    );
  });

  it("confirms a grounding's role, and says when it went as a request", async () => {
    api.fetchEntities.mockResolvedValue({ can_create: true, entities: [PARTY] });
    api.fetchEntity.mockResolvedValue(detail(true));
    api.updateEntity.mockResolvedValue({ name: "party" });
    api.confirmGroundingRole.mockResolvedValue({ requested: 12 });
    const user = userEvent.setup();
    render(<EntitiesPage />, { initialEntries: ["/context/entities?entity=party"] });
    await user.click(await screen.findByTestId("entity-edit-party"));
    const role = await screen.findByTestId("entity-edit-role-2.holder");
    await user.click(role);
    const listbox = document.getElementById(role.getAttribute("aria-controls") ?? "");
    expect(listbox).not.toBeNull();
    await user.click(
      within(listbox as HTMLElement).getByRole("option", { name: "Name", hidden: true }),
    );
    await user.click(screen.getByTestId("entity-edit-submit"));
    expect(api.confirmGroundingRole).toHaveBeenCalledWith(2, "holder", {
      role: "name",
      key_space: null,
      separator: null,
    });
    // REQ-2386: the save is confirmed by a green toast, not an inline banner.
    const said = "Saved. 1 role change was sent to its domain's stewards.";
    await waitFor(() => expect(toast.notifySuccess).toHaveBeenCalledWith(said));
    expect(screen.queryByText(said)).toBeNull();
  });

  it("starts an undecided column at Undecided and withdraws it once moved to Not a source (REQ-2281)", async () => {
    api.fetchEntities.mockResolvedValue({ can_create: true, entities: [PARTY] });
    api.fetchEntity.mockResolvedValue(detail(true));
    api.updateEntity.mockResolvedValue({ name: "party" });
    api.withdrawGroundingRole.mockResolvedValue({ entities: ["party"] });
    const user = userEvent.setup();
    render(<EntitiesPage />, { initialEntries: ["/context/entities?entity=party"] });
    await user.click(await screen.findByTestId("entity-edit-party"));
    const role = await screen.findByTestId("entity-edit-role-2.holder");
    expect(role).toHaveValue("Undecided");
    await user.click(role);
    const listbox = document.getElementById(role.getAttribute("aria-controls") ?? "");
    expect(listbox).not.toBeNull();
    expect(
      within(listbox as HTMLElement)
        .getAllByRole("option", { hidden: true })
        .map((o) => o.textContent),
    ).toEqual(["Name", "Identifier", "Alias", "Undecided", "Not a source"]);
    await user.click(
      within(listbox as HTMLElement).getByRole("option", { name: "Not a source", hidden: true }),
    );
    expect(screen.getByTestId("entity-edit-role-2.holder")).toHaveValue("Not a source");
    await user.click(screen.getByTestId("entity-edit-submit"));
    await waitFor(() => expect(api.updateEntity).toHaveBeenCalled());
    expect(api.withdrawGroundingRole).toHaveBeenCalledTimes(1);
    expect(api.withdrawGroundingRole).toHaveBeenCalledWith(2, "holder");
    expect(api.confirmGroundingRole).not.toHaveBeenCalled();
  });

  it("starts a withdrawn column at Not a source, offers no Undecided, and sends nothing untouched (REQ-2281)", async () => {
    const WITHDRAWN = grounding({
      table_id: 3,
      table_name: "leads",
      column_name: "contact",
      role: null,
      key_space: null,
      suggested: { role: "name", key_space: null },
      source: false,
      not_a_source: "withdrawn",
    });
    api.fetchEntities.mockResolvedValue({ can_create: true, entities: [PARTY] });
    api.fetchEntity.mockResolvedValue({
      ...detail(true),
      groundings: [EMAIL, NAME, PENDING, WITHDRAWN],
    });
    api.updateEntity.mockResolvedValue({ name: "party" });
    const user = userEvent.setup();
    render(<EntitiesPage />, { initialEntries: ["/context/entities?entity=party"] });
    await user.click(await screen.findByTestId("entity-edit-party"));
    const role = await screen.findByTestId("entity-edit-role-3.contact");
    expect(role).toHaveValue("Not a source");
    expect(screen.getByTestId("entity-edit-role-2.holder")).toHaveValue("Undecided");
    await user.click(role);
    const listbox = document.getElementById(role.getAttribute("aria-controls") ?? "");
    expect(listbox).not.toBeNull();
    expect(
      within(listbox as HTMLElement)
        .getAllByRole("option", { hidden: true })
        .map((o) => o.textContent),
    ).toEqual(["Name", "Identifier", "Alias", "Not a source"]);
    await user.keyboard("{Escape}");
    await user.click(screen.getByTestId("entity-edit-submit"));
    await waitFor(() => expect(api.updateEntity).toHaveBeenCalled());
    // Neither the undecided nor the withdrawn column was touched.
    expect(api.withdrawGroundingRole).not.toHaveBeenCalled();
    expect(api.confirmGroundingRole).not.toHaveBeenCalled();
  });

  it("withdraws a column moved from a role to Not a source (REQ-2281)", async () => {
    api.fetchEntities.mockResolvedValue({ can_create: true, entities: [PARTY] });
    api.fetchEntity.mockResolvedValue(detail(true));
    api.updateEntity.mockResolvedValue({ name: "party" });
    api.withdrawGroundingRole.mockResolvedValue({ entities: ["party"] });
    const user = userEvent.setup();
    render(<EntitiesPage />, { initialEntries: ["/context/entities?entity=party"] });
    await user.click(await screen.findByTestId("entity-edit-party"));
    const role = await screen.findByTestId("entity-edit-role-1.full_name");
    await user.click(role);
    const listbox = document.getElementById(role.getAttribute("aria-controls") ?? "");
    expect(listbox).not.toBeNull();
    // A decided column is never offered Undecided.
    expect(
      within(listbox as HTMLElement)
        .getAllByRole("option", { hidden: true })
        .map((o) => o.textContent),
    ).toEqual(["Name", "Identifier", "Alias", "Not a source"]);
    await user.click(
      within(listbox as HTMLElement).getByRole("option", { name: "Not a source", hidden: true }),
    );
    await user.click(screen.getByTestId("entity-edit-submit"));
    await waitFor(() => expect(api.updateEntity).toHaveBeenCalled());
    expect(api.withdrawGroundingRole).toHaveBeenCalledTimes(1);
    expect(api.withdrawGroundingRole).toHaveBeenCalledWith(1, "full_name");
  });

  it("blocks Save until an identifier kind with no stated rules has rules picked (REQ-2281)", async () => {
    // The maintainer's case: an entity made with e164_phone and no rules; only lei and
    // email_address have rules the requirement states.
    const PHONE = { ...EMAIL, column_name: "phone", key_space: "e164_phone" };
    api.fetchEntities.mockResolvedValue({ can_create: true, entities: [PARTY] });
    api.fetchEntity.mockResolvedValue({ ...detail(true), groundings: [EMAIL, NAME, PHONE] });
    api.updateEntity.mockResolvedValue({ name: "party" });
    const user = userEvent.setup();
    render(<EntitiesPage />, { initialEntries: ["/context/entities?entity=party"] });
    await user.click(await screen.findByTestId("entity-edit-party"));
    const rules = await screen.findByRole("combobox", { name: "e164_phone rules" });
    await user.click(screen.getByTestId("entity-edit-submit"));
    expect(api.updateEntity).not.toHaveBeenCalled();
    expect(rules).toHaveAttribute("aria-invalid", "true");
    await user.click(rules);
    await user.click(
      within(
        document.getElementById(rules.getAttribute("aria-controls") ?? "") as HTMLElement,
      ).getByRole("option", { name: "Phone number (E.164)", hidden: true }),
    );
    await user.click(screen.getByTestId("entity-edit-submit"));
    expect(api.updateEntity).toHaveBeenCalledWith(
      "party",
      expect.objectContaining({
        normalization: {
          name: ["trim", "fold_name"],
          identifier: { e164_phone: ["e164"], email_address: ["trim", "lowercase"] },
        },
      }),
    );
  });

  it("asks for a newly chosen identifier kind's rules and saves them before the role (REQ-2281)", async () => {
    api.fetchEntities.mockResolvedValue({ can_create: true, entities: [PARTY] });
    api.fetchEntity.mockResolvedValue(detail(true));
    api.updateEntity.mockResolvedValue({ name: "party" });
    api.confirmGroundingRole.mockResolvedValue({});
    const order: string[] = [];
    api.updateEntity.mockImplementation(async () => {
      order.push("update");
      return { name: "party" };
    });
    api.confirmGroundingRole.mockImplementation(async () => {
      order.push("role");
      return {};
    });
    const user = userEvent.setup();
    render(<EntitiesPage />, { initialEntries: ["/context/entities?entity=party"] });
    await user.click(await screen.findByTestId("entity-edit-party"));
    const role = await screen.findByTestId("entity-edit-role-2.holder");
    await user.click(role);
    const listbox = document.getElementById(role.getAttribute("aria-controls") ?? "");
    await user.click(
      within(listbox as HTMLElement).getByRole("option", { name: "Identifier", hidden: true }),
    );
    const kind = screen.getByTestId("entity-edit-kind-2.holder");
    await user.type(kind, "e164_phone");
    await user.click(kind);
    const kinds = document.getElementById(kind.getAttribute("aria-controls") ?? "");
    await user.click(
      within(kinds as HTMLElement).getByRole("option", {
        name: "Create kind e164_phone",
        hidden: true,
      }),
    );
    const rules = await screen.findByRole("combobox", { name: "e164_phone rules" });
    await user.click(screen.getByTestId("entity-edit-submit"));
    expect(api.updateEntity).not.toHaveBeenCalled();
    await user.click(rules);
    await user.click(
      within(
        document.getElementById(rules.getAttribute("aria-controls") ?? "") as HTMLElement,
      ).getByRole("option", { name: "Phone number (E.164)", hidden: true }),
    );
    await user.click(screen.getByTestId("entity-edit-submit"));
    await waitFor(() =>
      expect(toast.notifySuccess).toHaveBeenCalledWith(expect.stringMatching(/^Saved/)),
    );
    expect(order).toEqual(["update", "role", "update"]);
    expect(api.updateEntity).toHaveBeenNthCalledWith(1, "party", {
      normalization: {
        name: ["trim", "fold_name"],
        identifier: { e164_phone: ["e164"], email_address: ["trim", "lowercase"] },
      },
    });
  });

  it("lets a steward reverse an exclusion only with a reason", async () => {
    api.fetchEntities.mockResolvedValue({ can_create: true, entities: [PARTY] });
    api.fetchEntity.mockResolvedValue(detail(true));
    api.reverseEntityExclusion.mockResolvedValue({ id: 3 });
    render(<EntitiesPage />, {
      initialEntries: ["/context/entities?entity=party&section=matching"],
    });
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
      scan: {
        state: "failed",
        refreshed_at: "2026-11-30 11:00:00",
        built_at: "2026-11-30 10:00:00",
        domains: [],
        error: "boom",
      },
    } satisfies EntitySummary;
    api.fetchEntities.mockResolvedValue({ can_create: false, entities: [PARTY, failed] });
    render(<EntitiesPage />);
    const built = await screen.findByTestId("entity-scan-party");
    expect(built.textContent).toContain("Built");
    expect(built.textContent).toContain("2026-11-30 10:00:00");
    expect((await screen.findByTestId("entity-scan-vessel")).textContent).toContain("Failed");
  });

  it("shows the scan status, last built time and error on the Overview tab", async () => {
    api.fetchEntities.mockResolvedValue({ can_create: false, entities: [PARTY] });
    api.fetchEntity.mockResolvedValue({
      ...detail(false),
      scan: {
        state: "failed",
        refreshed_at: "2026-11-30 11:00:00",
        built_at: "2026-11-30 10:00:00",
        domains: [],
        error: "boom",
      },
    });
    render(<EntitiesPage />, { initialEntries: ["/context/entities?entity=party"] });
    const scan = await screen.findByTestId("entity-scan-detail-party");
    expect(scan.textContent).toContain("Failed");
    expect(scan.textContent).toContain("boom");
    expect(within(scan).getByTestId("entity-scan-detail-party-built").textContent).toContain(
      "2026-11-30 10:00:00",
    );
  });

  it("lets a steward refresh an entity from its panel", async () => {
    api.fetchEntities.mockResolvedValue({ can_create: true, entities: [PARTY] });
    api.fetchEntity.mockResolvedValue(detail(true));
    api.refreshEntity.mockResolvedValue({ name: "party", schema_rebuilt: false, scan: PARTY.scan });
    render(<EntitiesPage />, { initialEntries: ["/context/entities?entity=party"] });
    await userEvent.click(await screen.findByTestId("entity-refresh-party"));
    expect(api.refreshEntity).toHaveBeenCalledWith("party");
  });

  it("shows the server's refusal of an entity in its panel", async () => {
    const refusal =
      "Entity 'party' has aliases stored before aliases kept their own text: 'bobby'; remove them and add them again, or reset the store";
    api.fetchEntities.mockResolvedValue({ can_create: true, entities: [PARTY] });
    api.fetchEntity.mockRejectedValue(new Error(refusal));
    render(<EntitiesPage />, { initialEntries: ["/context/entities?entity=party"] });
    const shown = await screen.findByTestId("entity-detail-error-party");
    expect(shown.textContent).toBe(refusal);
    // In the detail panel, not above the list.
    expect(screen.getByTestId("entities-split")).toContainElement(shown);
    expect(screen.getByTestId("entity-row-party")).toBeInTheDocument();
  });

  it("shows a refresh the server refuses in the panel by its message", async () => {
    const refusal =
      "Aliases 'Acme, Inc' and 'acme inc' of entity 'party' fold together under its name rules but mean different things; remove one";
    api.fetchEntities.mockResolvedValue({ can_create: true, entities: [PARTY] });
    api.fetchEntity.mockResolvedValue(detail(true));
    api.refreshEntity.mockRejectedValue(new Error(refusal));
    render(<EntitiesPage />, { initialEntries: ["/context/entities?entity=party"] });
    await userEvent.click(await screen.findByTestId("entity-refresh-party"));
    expect((await screen.findByTestId("entity-problem-party")).textContent).toBe(refusal);
  });

  it("finds each entity by every text its row shows", async () => {
    const source = PARTY.sources[0];
    const vessel = {
      ...PARTY,
      name: "vessel",
      definition: "A ship we charter",
      owner: "fleet@acme",
      sources: [
        { ...source, domain_id: "ops", table_id: 4, table_name: "ships", column_name: "imo" },
        { ...source, domain_id: "trade", table_id: 5, table_name: "voyages", column_name: "imo" },
      ],
      hidden_sources: 0,
      scan: {
        state: "failed",
        refreshed_at: "2026-11-29 08:15:00",
        built_at: null,
        domains: [],
        error: "boom",
      },
    } satisfies EntitySummary;
    api.fetchEntities.mockResolvedValue({ can_create: false, entities: [PARTY, vessel] });
    render(<EntitiesPage />);
    await screen.findByTestId("entity-row-vessel");
    await expectFilterFindsEveryCell(screen.getByTestId("entities-filter"), () =>
      screen.getByTestId("entities-table"),
    );
  });
});
