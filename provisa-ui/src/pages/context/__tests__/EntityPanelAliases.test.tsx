// Copyright (c) 2026 Kenneth Stott
// Canary: 7812aaeb-c703-4bb4-8356-349e70ce9c71
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.

// REQ-2281 (amended 2026-12-09, ONE ALIASES SECTION): an entity's typed alias entries and its alias
// tables are one Aliases section, read only and in the edit form, its explanation behind the (?)
// beside the title. The edit form removes and adds the typed entries an edit changes on Save.

import { describe, it, expect, vi, beforeEach } from "vitest";
import { render, screen, within } from "../../../test-utils/render";
import userEvent from "@testing-library/user-event";
import type { EntityDetail, TermGrounding } from "../../../api/entities";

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

const graphApi = vi.hoisted(() => ({
  fetchStatingRelationships: vi.fn(),
}));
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
vi.mock("../../../components/graph3d/OntologyGraph", () => ({
  EntityMap: ({ focus }: { focus: string | null }) => (
    <div data-testid="entity-map-stub">{focus ?? "every entity"}</div>
  ),
}));

import { EntitiesPage } from "../EntitiesPage";

const EMAIL: TermGrounding = {
  term_id: 7,
  term_name: "party",
  domain_id: "crm",
  table_id: 1,
  table_name: "customers",
  column_name: "email",
  alias: null,
  column_alias: null,
  data_type: "varchar",
  integer: false,
  text: true,
  value_kind: false,
  key: false,
  role: "identifier",
  key_space: "email_address",
  separator: null,
  text_array: false,
  suggested: { role: "identifier", key_space: "email_address" },
  source: true,
  not_a_source: null,
  references: null,
};

const PARTY: EntityDetail = {
  name: "party",
  term_id: 7,
  hub_table_id: -1007,
  kind: "resolved",
  definition: "Someone we deal with",
  normalization: {},
  canonical: [{ table_id: 1, column_name: "email" }],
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
  sources: [],
  hidden_sources: 0,
  scan: {
    state: "built",
    refreshed_at: "2026-11-30 10:00:00",
    built_at: "2026-11-30 10:00:00",
    domains: ["crm"],
    error: null,
  },
  can_edit: false,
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
  groundings: [EMAIL],
  hidden_groundings: 0,
  kinds: [{ id: "email_address", label: "Email address", numeric: false }],
  aliases: [],
  alias_lists: [],
  crosswalks: [],
  exclusions: [],
};

beforeEach(() => {
  vi.clearAllMocks();
  api.fetchGoldenRecords.mockResolvedValue({ views: [], hidden_count: 0, domains: [] });
  localStorage.clear();
  navDomains.reset();
  api.fetchEntityReferences.mockResolvedValue({ references: {}, hidden_count: 0 });
  graphApi.fetchStatingRelationships.mockResolvedValue({ relationships: [], hidden_count: 0 });
});

const TYPED = { alias: "IBM", canonical: "Acme Labs", negative: false, reason: null };
const NEVER = { alias: "noreply@x.com", canonical: null, negative: true, reason: "system" };
const TABLE = {
  table_id: 4,
  canonical_column: "canon",
  alias_column: "nick",
  score_column: null,
  cutoff: null,
  hidden: false as const,
  domain_id: "ref",
  table_name: "nicknames",
  canonical: "ref.nicknames.canon",
  alias: "ref.nicknames.nick",
  score: null,
  // The table is served as known_as; its nick column as nickname; canon has no alias.
  shown: { canonical: "ref.known_as.canon", alias: "ref.known_as.nickname", score: null },
};
const BOTH: EntityDetail = { ...PARTY, aliases: [TYPED, NEVER], alias_lists: [TABLE] };

async function matchingTab(entity: EntityDetail, canCreate = false) {
  api.fetchEntities.mockResolvedValue({ can_create: canCreate, entities: [entity] });
  api.fetchEntity.mockResolvedValue(entity);
  render(<EntitiesPage />, { initialEntries: ["/context/entities?entity=party&section=overview"] });
  const panel = await screen.findByTestId("entity-detail-party");
  await userEvent.click(within(panel).getByTestId("entity-tab-matching"));
  return panel;
}

describe("EntityPanel Aliases section", () => {
  it("lists the typed entries and the alias tables in one Aliases section", async () => {
    const panel = await matchingTab(BOTH);
    const section = within(panel).getByTestId("entity-aliases-section");
    expect(within(panel).getAllByText("Aliases", { exact: true })).toHaveLength(1);
    expect(panel.textContent).not.toContain("Alias lists");
    const items = within(within(section).getByTestId("entity-aliases")).getAllByRole("listitem");
    expect(items.map((li) => li.textContent)).toEqual([
      "IBM matches as Acme Labs",
      "noreply@x.com never matches: system",
      "ref.known_as.nickname matches as ref.known_as.canon",
    ]);
    // The explanation is behind the (?) beside the title, not in the panel.
    expect(section.textContent).not.toContain("the typed entry wins");
    const help = within(section).getByRole("img");
    expect(help.getAttribute("aria-label")).toContain("the typed entry wins");
    // Read only: nothing here edits an alias.
    expect(within(section).queryByRole("button")).toBeNull();
    expect(within(section).queryByRole("textbox")).toBeNull();
  });

  it("says there are no aliases when there are neither entries nor tables", async () => {
    const panel = await matchingTab(PARTY);
    const section = within(panel).getByTestId("entity-aliases-section");
    expect(section.textContent).toContain("No aliases.");
    expect(within(section).queryByTestId("entity-aliases")).toBeNull();
  });

  it("edits both kinds in one Aliases fold and saves the typed changes", async () => {
    api.updateEntity.mockResolvedValue({});
    api.removeEntityAlias.mockResolvedValue({});
    api.addEntityAlias.mockResolvedValue({});
    await matchingTab({ ...BOTH, can_edit: true }, true);
    await userEvent.click(screen.getByTestId("entity-edit-party"));
    const form = await screen.findByTestId("entity-edit-form");
    expect(within(form).queryByText("Alias lists")).toBeNull();
    const list = within(form).getByTestId("entity-edit-aliases");
    expect(
      within(list)
        .getAllByRole("listitem")
        .map((li) => li.textContent),
    ).toEqual([
      "IBM matches as Acme Labs",
      "noreply@x.com never matches: system",
      "ref.known_as.nickname matches as ref.known_as.canon",
    ]);
    await userEvent.click(within(form).getByTestId("entity-edit-alias-remove-IBM"));
    await userEvent.type(within(form).getByTestId("entity-edit-alias-name"), "Big Blue");
    await userEvent.type(
      within(form).getByTestId("entity-edit-alias-other"),
      "International Business Machines",
    );
    await userEvent.click(within(form).getByTestId("entity-edit-alias-add"));
    expect(within(form).getByTestId("entity-edit-alias-Big Blue").textContent).toBe(
      "Big Blue matches as International Business Machines",
    );
    await userEvent.click(screen.getByTestId("entity-edit-submit"));
    await vi.waitFor(() => expect(api.addEntityAlias).toHaveBeenCalled());
    expect(api.updateEntity.mock.calls.at(-1)?.[1].alias_lists).toEqual([
      {
        table_id: 4,
        canonical_column: "canon",
        alias_column: "nick",
        score_column: null,
        cutoff: null,
      },
    ]);
    expect(api.removeEntityAlias.mock.calls).toEqual([["party", "IBM"]]);
    expect(api.addEntityAlias.mock.calls).toEqual([
      ["party", { alias: "Big Blue", canonical: "International Business Machines" }],
    ]);
  });
});

// REQ-2281 (amended 2026-12-20, THE MDM ADAPTER IS BACK IN SCOPE): the panel lists the entity's
// cross-reference tables, read only; the edit form holds them and sends them back on save.
const XREF = {
  table_id: 3,
  golden_column: "rowid_object",
  system_column: "rowid_system",
  source_table_column: null,
  key_column: "pkey_src_object",
  hidden: false as const,
  table: "mdm.c_party_xref",
  mappings: [
    {
      system: "CRM",
      source_table: null,
      table_id: 1,
      separator: null,
      columns: ["id"],
      table: "crm.customers",
    },
  ],
  // The table is served as party_links; its golden id column as golden_id; the rest have no alias.
  shown: {
    table: "mdm.party_links",
    golden_column: "golden_id",
    system_column: "rowid_system",
    key_column: "pkey_src_object",
    mappings: [{ system: "CRM", source_table: null, table: "crm.customers" }],
  },
};

describe("EntityPanel names tables and columns as SQL serves them", () => {
  it("in the references, whose keys stay the registered names", async () => {
    const link = { hub_key: "k1", score: 1, rung: "name", rung_key_space: null };
    api.fetchEntityReferences.mockResolvedValue({
      references: {
        crm: {
          get_customers: {
            eml: [{ ...link, raw_value: "b" }],
            nm: [{ ...link, raw_value: "Bob" }],
          },
          orders: { buyer: [{ ...link, raw_value: "Bob" }] },
        },
      },
      names: {
        crm: {
          get_customers: {
            eml: { alias: "customers", column_alias: "email" },
            nm: { alias: "customers", column_alias: null },
          },
          orders: { buyer: { alias: null, column_alias: null } },
        },
      },
      hidden_count: 0,
    });
    const panel = await matchingTab(PARTY);
    await userEvent.click(within(panel).getByTestId("entity-tab-references"));
    const listed = await within(panel).findByTestId("entity-references-crm");
    expect([...listed.querySelectorAll("code")].map((c) => c.textContent)).toEqual([
      "customers.email",
      "customers.nm",
      "orders.buyer",
    ]);
    expect(
      within(listed).getByTestId("entity-reference-rungs-crm.get_customers.eml"),
    ).toBeInTheDocument();
  });

  it("in an exclusion's link, by the alias where one is set", async () => {
    const link = {
      id: 1,
      hub_key: "k1",
      reason: "another Bob",
      excluded_by: null,
      reversed: false,
      reversal_reason: null,
      domain_id: "crm",
      table_name: "get_customers",
      column_name: "eml",
      raw_value: "bob@x.com",
    };
    const panel = await matchingTab({
      ...PARTY,
      exclusions: [
        { ...link, alias: "customers", column_alias: "email" },
        { ...link, id: 2, alias: null, column_alias: null },
      ],
    });
    const listed = within(panel).getByTestId("entity-exclusions").textContent;
    expect(listed).toContain("customers.email");
    expect(listed).toContain("get_customers.eml");
  });
});

describe("EntityPanel Cross-reference tables section", () => {
  it("lists each cross-reference table with its columns and mappings, read only", async () => {
    const panel = await matchingTab({ ...PARTY, crosswalks: [XREF] });
    const section = within(panel).getByTestId("entity-crosswalks-section");
    const item = within(section).getByTestId("entity-crosswalk-0");
    expect(item.textContent).toBe(
      "mdm.party_links golden id golden_id, system rowid_system, key pkey_src_object: CRM to crm.customers",
    );
    expect(within(section).queryByRole("button")).toBeNull();
  });

  it("says there are none when the entity has none", async () => {
    const panel = await matchingTab(PARTY);
    const section = within(panel).getByTestId("entity-crosswalks-section");
    expect(section.textContent).toContain("No cross-reference tables.");
  });

  it("sends a held cross-reference table back as stored", async () => {
    api.updateEntity.mockResolvedValue({});
    await matchingTab({ ...PARTY, crosswalks: [XREF], can_edit: true }, true);
    await userEvent.click(screen.getByTestId("entity-edit-party"));
    const form = await screen.findByTestId("entity-edit-form");
    expect(within(form).getByTestId("entity-edit-crosswalk-0").textContent).toContain(
      "mdm.party_links",
    );
    await userEvent.click(screen.getByTestId("entity-edit-submit"));
    await vi.waitFor(() => expect(api.updateEntity).toHaveBeenCalled());
    expect(api.updateEntity.mock.calls.at(-1)?.[1].crosswalks).toEqual([
      {
        table_id: 3,
        golden_column: "rowid_object",
        system_column: "rowid_system",
        source_table_column: null,
        key_column: "pkey_src_object",
        mappings: [
          { system: "CRM", source_table: null, table_id: 1, separator: null, columns: ["id"] },
        ],
      },
    ]);
  });
});
