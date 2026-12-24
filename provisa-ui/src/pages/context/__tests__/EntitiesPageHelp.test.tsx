// Copyright (c) 2026 Kenneth Stott
// Canary: 03103636-bda5-41dd-84db-057b30c2fe22
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.

// REQ-2281, maintainer 2026-12-09: every explanation on the Entities page (its lead line, a
// section's description, a field's hint) is behind a (?), never prose on the page.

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
import { PAGE_HELP } from "../../../components/pageHelpRegistry";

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

describe("Entities page help", () => {
  it("draws no page title: its help is at the foot of the section's list", async () => {
    api.fetchEntities.mockResolvedValue({ can_create: true, entities: [PARTY] });
    render(<EntitiesPage />);
    expect(await screen.findByTestId("entities-filter")).toBeInTheDocument();
    expect(screen.queryByTestId("page-title")).toBeNull();
    expect(PAGE_HELP["/context/entities"].placement).toBe("list");
  });

  it("keeps every explanation behind a (?), none inline (maintainer 2026-12-09, REQ-2281)", async () => {
    const party = { ...PARTY, can_edit: true };
    api.fetchEntities.mockResolvedValue({ can_create: true, entities: [party] });
    api.fetchEntity.mockResolvedValue(party);
    const user = userEvent.setup();
    render(<EntitiesPage />, {
      initialEntries: ["/context/entities?entity=party&section=overview"],
    });
    const panel = await screen.findByTestId("entity-detail-party");
    // An explanation is the (?)'s name and nowhere in the page's text.
    const behindHelp = (text: string) => {
      expect(screen.getAllByRole("img", { name: text }).length).toBeGreaterThan(0);
      expect(screen.queryByText(text)).toBeNull();
    };
    // The page's lead line is a paragraph of the page's own (?).
    expect(PAGE_HELP["/context/entities"].more).toContain("entitiesPage.intro");
    expect(screen.queryByTestId("entities-intro")).toBeNull();
    expect(screen.queryByText(/An entity says which records across sources/)).toBeNull();
    await user.click(within(panel).getByTestId("entity-tab-sources"));
    for (const [id, text] of [
      [
        "entity-attributes",
        "From the term: the columns of its Classes' tables other than keys and identifiers, each named by the Property grounded in it. Each attribute's value is chosen by its own rule.",
      ],
      [
        "entity-canonical",
        "Name and identifier groundings in order of precedence: the first one linked to a hub row gives its display name and reference identifiers.",
      ],
    ]) {
      const section = within(panel).getByTestId(id);
      expect(section.querySelector(".panel-section__description")).toBeNull();
      expect(
        section.querySelector(".panel-section__title")!.querySelector('[role="img"]'),
      ).toHaveAttribute("aria-label", text);
      behindHelp(text);
    }
    await user.click(within(panel).getByTestId("entity-tab-references"));
    const edges = await within(panel).findByTestId("entity-edges");
    expect(edges.querySelector(".panel-section__description")).toBeNull();
    behindHelp(
      "The registered relationships that state this entity's edges. Edges follow from relationship kinds; change them on the Relationships page.",
    );
    await user.click(screen.getByTestId("entity-edit-party"));
    await screen.findByTestId("entity-edit-form");
    for (const text of [
      "Applied to every name before names are compared.",
      "Applied to every identifier of this kind before identifiers are compared.",
      "What a reader sees of references in domains they cannot read.",
      "How a hub row's display name and attributes are chosen without a canonical source.",
      "In order of precedence, as picked: the first picked ranks highest.",
      "From the term: the columns of its Classes' tables other than keys and identifiers, each named by the Property grounded in it. Each attribute's value is chosen by its own rule.",
    ])
      behindHelp(text);
  });
});
