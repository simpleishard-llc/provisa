// Copyright (c) 2026 Kenneth Stott
// Canary: dbc746bd-39cd-4ce1-baf8-4f8be5d3dee2
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.

// REQ-2281, maintainer 2026-12-09: the entity panel's Sources tab states facts. Its groundings
// section is titled "Sources" (REQ-2459, amended 2026-12-24: the first of the two groups) with no description; it draws no Attributes section when the
// entity has no attributes, and read only no Canonical sources section when none are set (the edit
// form keeps the field so a steward can add them).

import { describe, it, expect, vi, beforeEach } from "vitest";
import { render, screen, waitFor, within } from "../../../test-utils/render";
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
    interval_minutes: 5,
    entities: ["party"],
    can_edit: false,
  })),
}));
vi.mock("../../../api/entityText", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../../../api/entityText")>()),
  ...textApi,
}));

// REQ-2459: the ERD, drawn in the list's place, stood in for by what it is opened on.
vi.mock("../../../components/erd/ErdView", () => import("../../../test-utils/erdViewStub"));

import { entityHref } from "../../../lib/entityHref";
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
  attribute: false,
  references: null,
};

const PARTY: EntityDetail = {
  name: "party",
  term_id: 7,
  hub_table_id: -1007,
  text_type: null,
  definition_generated: false,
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
  hub_size_limit: 1000,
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
  exclusions: [],
};

beforeEach(() => {
  vi.clearAllMocks();
  auth.capabilities = ["glossary_read"];
  api.fetchGoldenRecords.mockResolvedValue({
    views: [],
    hidden_count: 0,
    domains: [],
    built: true,
  });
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
  it("titles the groundings section Sources, with no description", async () => {
    const { panel } = await sourcesTab(PARTY);
    const section = within(panel).getByTestId("entity-groundings");
    expect(within(section).getByText("Sources", { exact: true })).toBeInTheDocument();
    expect(section.textContent).not.toContain("and roles");
    expect(section.textContent).not.toContain("A grounding with a confirmed role is a source");
  });

  // REQ-2281 (amended 2026-12-27, ONE KIND OF ENTITY)
  it("counts names found in text as a source, and links to the type's handling", async () => {
    const { panel } = await sourcesTab({
      ...PARTY,
      groundings: [],
      hidden_groundings: 0,
      text_type: "organization",
      definition_generated: true,
    });
    const source = within(panel).getByTestId("entity-text-source");
    expect(source).toHaveTextContent("records of this entity: Organization.");
    expect(within(source).getByTestId("entity-text-handling")).toHaveTextContent(
      "How names found in text are handled",
    );
    expect(panel).not.toHaveTextContent("grounded to no column");
    await userEvent.click(within(panel).getByTestId("entity-tab-overview"));
    expect(within(panel).getByTestId("entity-definition-generated")).toHaveTextContent("Generated");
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

  it("shows a foreign key under Refers to this entity with its relationship, not among the groundings", async () => {
    // REQ-2281 (amended 2026-12-10): playgroup_members.pet_id references pets through
    // pets-in-playgroups; it takes no role, so it is listed apart from the sources (REQ-2459).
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
    expect(within(section).getByText("Refers to this entity", { exact: true })).toBeInTheDocument();
    const item = within(section).getByTestId("entity-referenced-by-3.pet_id");
    expect(item.textContent).toContain("crm.playgroup_members.pet_id");
    expect(item.textContent).toContain("refers to pets.id, by pets-in-playgroups");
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
      "refers to owners.email_address, by referred_by",
    );
    expect(shown("entity-attributes")).toContain("buyers.nickname");
    expect(shown("entity-attributes")).toContain("customers.nick");
  });

  it("links every column it names to that column (REQ-2277)", async () => {
    auth.capabilities = ["glossary_read", "table_registration"];
    const FK: TermGrounding = {
      ...EMAIL,
      table_id: 3,
      table_name: "playgroup_members",
      column_name: "pet_id",
      role: null,
      source: false,
      not_a_source: "foreign_key",
      references: {
        entity: "party",
        relationship: "pets-in-playgroups",
        table_name: "pets",
        column_name: "id",
        alias: null,
        column_alias: null,
        table_id: 9,
      },
    };
    const attribute = PARTY.attributes[0];
    const two = {
      ...attribute,
      columns: [attribute.columns[0], { ...attribute.columns[0], table_id: 2, column_name: "aka" }],
    };
    const { panel } = await sourcesTab({ ...PARTY, attributes: [two], groundings: [EMAIL, FK] });
    const links = (testId: string) =>
      within(within(panel).getByTestId(testId))
        .getAllByRole("link")
        .map((a) => [a.textContent, a.getAttribute("href")]);
    const column = (table: number, name: string) => entityHref("column", name, table);
    expect(links("entity-attribute-nickname")).toEqual([
      ["customers.nick", column(1, "nick")],
      ["customers.aka", column(2, "aka")],
    ]);
    expect(within(panel).getByTestId("entity-attribute-nickname").textContent).toContain(
      "customers.nick, customers.aka",
    );
    expect(links("entity-canonical-list")).toEqual([["crm.customers.email", column(1, "email")]]);
    expect(links("entity-referenced-by-3.pet_id")).toEqual([
      ["crm.playgroup_members.pet_id", column(3, "pet_id")],
      ["pets.id", column(9, "id")],
    ]);
  });

  it("draws no Refers to this entity section when no foreign key references the entity", async () => {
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

describe("the Attribute choice (REQ-2281)", () => {
  it("offers Attribute for a column left out and sends it once chosen (REQ-2281)", async () => {
    // Amended 2026-12-27, ATTRIBUTE IS A CHOICE.
    const SPECIALTY = {
      ...EMAIL,
      table_id: 3,
      table_name: "vets",
      column_name: "specialty",
      role: null,
      key_space: null,
      suggested: { role: "name", key_space: null },
      source: false,
      not_a_source: "withdrawn",
      attribute: true,
    } as const;
    const CLINIC = {
      ...SPECIALTY,
      column_name: "clinic",
      not_a_source: "role_unconfirmed" as const,
    };
    api.fetchEntities.mockResolvedValue({ can_create: true, entities: [PARTY] });
    api.fetchEntity.mockResolvedValue({
      ...PARTY,
      can_edit: true,
      groundings: [EMAIL, SPECIALTY, CLINIC],
    });
    api.updateEntity.mockResolvedValue({ name: "party" });
    api.confirmGroundingRole.mockResolvedValue({ entities: ["party"] });
    const user = userEvent.setup();
    render(<EntitiesPage />, {
      initialEntries: ["/context/entities?entity=party&section=overview"],
    });
    await user.click(await screen.findByTestId("entity-edit-party"));
    const kept = "Attribute (value kept, not matched)";
    const role = await screen.findByTestId("entity-edit-role-3.specialty");
    expect(role).toHaveValue("Leave out");
    expect(screen.getByTestId("entity-edit-role-3.clinic")).toHaveValue(kept);
    await user.click(role);
    const listbox = document.getElementById(role.getAttribute("aria-controls") ?? "");
    expect(
      within(listbox as HTMLElement)
        .getAllByRole("option", { hidden: true })
        .map((o) => o.textContent),
    ).toEqual(["Name", "Identifier", "Alias", kept, "Leave out"]);
    await user.click(
      within(listbox as HTMLElement).getByRole("option", { name: kept, hidden: true }),
    );
    await user.click(screen.getByTestId("entity-edit-submit"));
    await waitFor(() => expect(api.updateEntity).toHaveBeenCalled());
    expect(api.confirmGroundingRole.mock.calls).toEqual([
      [3, "specialty", { role: "attribute", key_space: null, separator: null }],
    ]);
    expect(api.withdrawGroundingRole).not.toHaveBeenCalled();
  });
});
