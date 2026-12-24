// Copyright (c) 2026 Kenneth Stott
// Canary: dbc746bd-39cd-4ce1-baf8-4f8be5d3dee2
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.

// REQ-2281, maintainer 2026-12-09: the entity panel's Sources tab states facts. Its groundings
// section is titled "Groundings" with no description; it draws no Attributes section when the
// entity has no attributes, and read only no Canonical sources section when none are set (the edit
// form keeps the field so a steward can add them).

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

async function sourcesTab(entity: EntityDetail, canCreate = false) {
  api.fetchEntities.mockResolvedValue({ can_create: canCreate, entities: [entity] });
  api.fetchEntity.mockResolvedValue(entity);
  const view = render(<EntitiesPage />, {
    initialEntries: ["/context/entities?entity=party&section=overview"],
  });
  const panel = await screen.findByTestId("entity-detail-party");
  await userEvent.click(within(panel).getByTestId("entity-tab-sources"));
  return { panel, view };
}

describe("EntityPanel Sources tab", () => {
  it("titles the groundings section Groundings, with no description", async () => {
    const { panel } = await sourcesTab(PARTY);
    const section = within(panel).getByTestId("entity-groundings");
    expect(within(section).getByText("Groundings", { exact: true })).toBeInTheDocument();
    expect(section.textContent).not.toContain("and roles");
    expect(section.textContent).not.toContain("A grounding with a confirmed role is a source");
  });

  it("draws the Attributes section when the entity has attributes", async () => {
    const { panel } = await sourcesTab(PARTY);
    expect(within(panel).getByTestId("entity-attribute-nickname")).toBeInTheDocument();
  });

  it("draws no Attributes section when the entity has none", async () => {
    const { panel } = await sourcesTab({ ...PARTY, attributes: [] });
    expect(within(panel).getByTestId("entity-groundings")).toBeInTheDocument();
    expect(within(panel).queryByTestId("entity-attributes")).toBeNull();
    expect(panel.textContent).not.toContain("Attributes");
  });

  it("draws the Canonical sources section read only when some are set", async () => {
    const { panel } = await sourcesTab(PARTY);
    expect(within(panel).getByTestId("entity-canonical")).toBeInTheDocument();
  });

  it("draws no Canonical sources section read only when none are set", async () => {
    const { panel } = await sourcesTab({ ...PARTY, canonical: [] });
    expect(within(panel).getByTestId("entity-groundings")).toBeInTheDocument();
    expect(within(panel).queryByTestId("entity-canonical")).toBeNull();
  });

  it("shows a foreign key under Referenced by with its relationship, not among the groundings", async () => {
    // REQ-2281 (amended 2026-12-10): playgroup_members.pet_id references pets through
    // pets-in-playgroups; it takes no role, so it is listed under Referenced by.
    const FK: TermGrounding = {
      ...EMAIL,
      table_id: 3,
      table_name: "playgroup_members",
      column_name: "pet_id",
      data_type: "integer",
      integer: true,
      text: false,
      role: null,
      key_space: null,
      suggested: null,
      source: false,
      not_a_source: "foreign_key",
      references: {
        entity: "party",
        relationship: "pets-in-playgroups",
        table_name: "pets",
        column_name: "id",
        alias: null,
        column_alias: null,
        table_id: 1,
      },
    };
    const { panel } = await sourcesTab({ ...PARTY, groundings: [EMAIL, FK] });
    const section = within(panel).getByTestId("entity-referenced-by");
    expect(within(section).getByText("Referenced by", { exact: true })).toBeInTheDocument();
    const item = within(section).getByTestId("entity-referenced-by-3.pet_id");
    expect(item.textContent).toContain("crm.playgroup_members.pet_id");
    expect(item.textContent).toContain("via pets-in-playgroups (pets.id)");
    const groundingsSection = within(panel).getByTestId("entity-groundings");
    expect(within(groundingsSection).queryByTestId("entity-grounding-3.pet_id")).toBeNull();
    expect(within(panel).queryByTestId("entity-not-a-source-toggle")).toBeNull();
  });

  it("names each table and column as SQL serves them: by the alias where one is set", async () => {
    const aliased: TermGrounding = {
      ...EMAIL,
      table_id: 4,
      table_name: "get_owners",
      column_name: "eml",
      alias: "owners",
      column_alias: "email_address",
    };
    const FK: TermGrounding = {
      ...aliased,
      column_name: "ref_id",
      column_alias: "referrer",
      source: false,
      not_a_source: "foreign_key",
      references: {
        entity: "party",
        relationship: "referred_by",
        table_id: 4,
        table_name: "get_owners",
        column_name: "eml",
        alias: "owners",
        column_alias: "email_address",
      },
    };
    const [attribute] = PARTY.attributes;
    const { panel } = await sourcesTab({
      ...PARTY,
      groundings: [EMAIL, aliased, FK],
      attributes: [
        {
          ...attribute,
          columns: [
            { ...attribute.columns[0], alias: "buyers", column_alias: "nickname" },
            ...attribute.columns,
          ],
        },
      ],
    });
    const shown = (id: string) => within(panel).getByTestId(id).textContent;
    expect(shown("entity-grounding-4.eml")).toContain("crm.owners.email_address");
    expect(shown("entity-grounding-1.email")).toContain("crm.customers.email");
    expect(shown("entity-referenced-by-4.ref_id")).toContain("crm.owners.referrer");
    expect(shown("entity-referenced-by-4.ref_id")).toContain(
      "via referred_by (owners.email_address)",
    );
    expect(shown("entity-attributes")).toContain("buyers.nickname");
    expect(shown("entity-attributes")).toContain("customers.nick");
  });

  it("draws no Referenced by section when no foreign key references the entity", async () => {
    const { panel } = await sourcesTab(PARTY);
    expect(within(panel).queryByTestId("entity-referenced-by")).toBeNull();
  });

  it("keeps Canonical sources in the edit form when none are set", async () => {
    const { panel } = await sourcesTab({ ...PARTY, canonical: [], can_edit: true }, true);
    expect(within(panel).queryByTestId("entity-canonical")).toBeNull();
    await userEvent.click(screen.getByTestId("entity-edit-party"));
    const form = await screen.findByTestId("entity-edit-form");
    expect(within(form).getByLabelText("Canonical sources")).toBeInTheDocument();
  });
});
