// Copyright (c) 2026 Kenneth Stott
// Canary: fa750381-b0be-4441-a5f2-53ff5d17c23e
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2459: the page has no diagram of its own: the ERD in its Entities view, in the list's place.

import { describe, it, expect, vi, beforeEach } from "vitest";
import { render, screen } from "../../../test-utils/render";
import userEvent from "@testing-library/user-event";
import type { EntityDetail, EntitySummary } from "../../../api/entities";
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
    interval_minutes: 5,
    entities: ["party"],
    can_edit: false,
  })),
}));
vi.mock("../../../api/entityText", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../../../api/entityText")>()),
  ...textApi,
}));

// REQ-2459: the ERD is EntitiesPageErd.test's: a canvas jsdom cannot draw.
vi.mock("../../../components/erd/ErdView", () => import("../../../test-utils/erdViewStub"));

// REQ-2450: the Records tab's own parts are RecordView.test's.
vi.mock("../../../api/entityRecord", () => ({
  fetchRecordCounts: async () => ({ built: true, records: 3, source_rows: 5, review: null }),
}));

import { EntitiesPage } from "../EntitiesPage";
import { mapTabHref } from "../mapTabLink";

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
  text_type: null,
  definition_generated: false,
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
  hub_size_limit: 1000,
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
  api.fetchGoldenRecords.mockResolvedValue({
    views: [],
    hidden_count: 0,
    domains: [],
    built: true,
  });
  api.fetchEntityReferences.mockResolvedValue({ references: {}, names: {}, hidden_count: 0 });
  graphApi.fetchStatingRelationships.mockResolvedValue({ relationships: [], hidden_count: 0 });
  localStorage.clear();
  navDomains.reset();
});

const COMPANY: EntitySummary = { ...PARTY, name: "company" };
describe("the ERD in the list's place", () => {
  const at = (address: string) => {
    api.fetchEntities.mockResolvedValue({ can_create: false, entities: [PARTY, COMPANY] });
    return render(<EntitiesPage />, { initialEntries: [address] });
  };
  const erd = () => screen.findByTestId("erd-view-stub");

  it("opens from the header and closes back to the list", async () => {
    at("/context/entities");
    expect(await screen.findByTestId("entity-row-party")).toBeInTheDocument();
    await userEvent.click(screen.getByTestId("entities-erd-toggle"));
    expect(await erd()).toHaveTextContent("entities none ?view=erd");
    expect(screen.queryByTestId("entities-table")).toBeNull();
    await userEvent.click(screen.getByTestId("entities-erd-toggle"));
    expect(await screen.findByTestId("entity-row-party")).toBeInTheDocument();
  });

  it("opens narrowed to the entity chosen", async () => {
    api.fetchEntity.mockResolvedValue(detail(false));
    at("/context/entities?entity=party");
    await userEvent.click(await screen.findByTestId("entities-erd-toggle"));
    expect(await erd()).toHaveTextContent(/entities party .*entities=party/);
  });

  it("opens the panel of an entity chosen on it, on its Records tab", async () => {
    api.fetchEntity.mockResolvedValue({ ...detail(false), name: "company" });
    at("/context/entities?view=erd&entity=party&tab=sources");
    await userEvent.click(await erd());
    expect(await screen.findByTestId("entity-detail-company")).toBeInTheDocument();
    expect(await screen.findByTestId("entity-records")).toBeInTheDocument();
    expect(screen.getByTestId("erd-view-stub")).toBeInTheDocument();
  });

  // Links to the Map tab, whose place it took.
  it.each([
    ["every entity", "?tab=map", "entities none ?view=erd&erdView=entities"],
    [
      "one entity",
      "?tab=map&focus=party",
      "entities none ?view=erd&erdView=entities&entities=party",
    ],
  ])("is where a link to the Map tab on %s leads", async (_of, search, drawn) => {
    at(`/context/entities${search}`);
    const [page, selected, query] = drawn.split(" ");
    const text = (await erd()).textContent as string;
    expect(text.startsWith(`${page} ${selected} `)).toBe(true);
    const sorted = (q: string) => [...new URLSearchParams(q)].sort();
    expect(sorted(text.split(" ")[2])).toEqual(sorted(query));
  });

  it("has the panel of the entity a Map tab link had picked", async () => {
    api.fetchEntity.mockResolvedValue(detail(false));
    at("/context/entities?tab=map&focus=party&of=party");
    expect(await erd()).toHaveTextContent(/entities party .*entities=party/);
    expect(await screen.findByTestId("entity-detail-party")).toBeInTheDocument();
  });

  it("is not where a Map tab link to a record leads: its record view is", async () => {
    expect(mapTabHref(new URLSearchParams("tab=map&of=party&row=k1"))).toBe(
      "/context/entities?entity=party&record=k1",
    );
    expect(mapTabHref(new URLSearchParams("tab=aliases"))).toBeNull();
  });
});
