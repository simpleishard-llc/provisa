// Copyright (c) 2026 Kenneth Stott
// Canary: 1f6d8b29-3e5a-4c74-9b02-d58e4a7c6f13
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.

// REQ-2281 (amended 2026-12-16): an entity's page shows the sections that define it, read from its
// term's Defined tags, on its Overview tab.

import { describe, it, expect, vi, beforeEach } from "vitest";
import { render, screen, within } from "../../../test-utils/render";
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

const libraryApi = vi.hoisted(() => ({ fetchTermDefiningSections: vi.fn() }));
vi.mock("../../../api/referenceLibrary", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../../../api/referenceLibrary")>()),
  ...libraryApi,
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

describe("EntityPanel defining sections", () => {
  it("shows the sections that define the entity, read from its term's Defined tags", async () => {
    libraryApi.fetchTermDefiningSections.mockResolvedValue([
      {
        key: "section:3:heading:Definitions",
        document_id: 3,
        document_title: "Client policy",
        section_heading: "Definitions",
        heading_path: "Definitions",
        section_page: null,
        state: "current",
        needs_review: false,
        cited_by: null,
      },
    ]);
    api.fetchEntities.mockResolvedValue({ can_create: false, entities: [PARTY] });
    api.fetchEntity.mockResolvedValue(PARTY);
    render(<EntitiesPage />, {
      initialEntries: ["/context/entities?entity=party&section=overview"],
    });
    const panel = await screen.findByTestId("entity-detail-party");
    const section = within(panel).getByTestId("entity-defined");
    expect(section.textContent).toContain("Defined in");
    const defined = await within(panel).findByTestId("entity-defined-party");
    expect(defined.textContent).toContain("Client policy · Definitions");
    expect(libraryApi.fetchTermDefiningSections).toHaveBeenCalledWith(PARTY.term_id);
  });

  it("says so when no section defines it", async () => {
    libraryApi.fetchTermDefiningSections.mockResolvedValue([]);
    api.fetchEntities.mockResolvedValue({ can_create: false, entities: [PARTY] });
    api.fetchEntity.mockResolvedValue(PARTY);
    render(<EntitiesPage />, {
      initialEntries: ["/context/entities?entity=party&section=overview"],
    });
    const panel = await screen.findByTestId("entity-detail-party");
    expect(await within(panel).findByTestId("entity-defined-party-empty")).toHaveTextContent(
      "No document section defines it yet",
    );
  });
});
