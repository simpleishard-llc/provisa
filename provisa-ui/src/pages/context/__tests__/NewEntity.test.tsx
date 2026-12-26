// Copyright (c) 2026 SimpleIsHard LLC
// Canary: 49c4cf68-2907-43c5-a3a8-6e30c4056512
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2281 (amended 2026-12-24, AN ENTITY CAN ALSO BE STARTED FROM THE ENTITIES PAGE): the Entities
// tab's + Entity, shown to the people Make an entity is shown to. Asserted here: it asks for the
// term first, those that can become an entity on top, each other with the server's reason and a
// link to the fix; a term picked opens the form Make an entity opens, and the entity made opens in
// the panel; where no term fits, it leads to creating one with the name typed; an empty list
// offers the same button.

import { describe, it, expect, vi, beforeEach } from "vitest";
import { act, render, screen, waitFor, within } from "../../../test-utils/render";
import userEvent from "@testing-library/user-event";
import type { EntitySummary, EntityTerm } from "../../../api/entities";
import { expectFilterFindsEveryCell } from "../../../test-utils/listFilter";
import { grounding } from "../../../test-utils/termGrounding";
import { navDomains } from "../../../test-utils/navDomains";

const auth = vi.hoisted(() => ({
  capabilities: ["glossary_read", "glossary_rw"],
  role: { id: "steward" },
}));
vi.mock("../../../context/AuthContext", () => ({ useAuth: () => auth }));
vi.mock("../../../context/DomainFilterContext", async () => ({
  useDomainFilter: (await import("../../../test-utils/navDomains")).useNavDomainFilter,
}));

const api = vi.hoisted(() => ({
  fetchEntities: vi.fn(),
  fetchEntity: vi.fn(),
  fetchEntityTerms: vi.fn(),
  fetchTermGroundings: vi.fn(),
  createEntity: vi.fn(),
}));
vi.mock("../../../api/entities", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../../../api/entities")>()),
  ...api,
}));

import { EntitiesPage } from "../EntitiesPage";
import { NewEntityPanel } from "../NewEntityPanel";

const term = (over: Partial<EntityTerm>): EntityTerm => ({
  term_id: 1,
  name: "vessel",
  definition: "A ship",
  domains: ["crm"],
  tables: [{ table_id: 11, name: "crm.vessels" }],
  hidden_tables: 0,
  entity: null,
  refusal: null,
  ...over,
});
const VESSEL = term({});
const HARBOR = term({
  term_id: 2,
  name: "harbor",
  definition: "Where a ship docks",
  tables: [],
  refusal: {
    code: "entity.term_without_name_or_identifier",
    params: { term: "harbor" },
    message: "Term 'harbor' has no text grounding",
  },
});
const PARTY = term({
  term_id: 3,
  name: "party",
  definition: "Someone we deal with",
  tables: [{ table_id: 12, name: "crm.customers" }],
  hidden_tables: 2,
  entity: "party",
  refusal: {
    code: "entity.name_taken",
    params: { name: "party" },
    message: "An entity named 'party' already exists",
  },
});

const entity = (name: string) =>
  ({
    name,
    definition: null,
    owner: null,
    domains: ["crm"],
    sources: [],
    hidden_sources: 0,
    scan: { state: "never", refreshed_at: null, built_at: null, domains: [], error: null },
  }) as unknown as EntitySummary;

beforeEach(() => {
  vi.clearAllMocks();
  localStorage.clear();
  navDomains.reset();
  auth.capabilities = ["glossary_read", "glossary_rw"];
  api.fetchEntities.mockResolvedValue({ can_create: true, entities: [entity("party")] });
  // Its panel's own reads are EntitiesPage.test's: the server's answer stands in for them.
  api.fetchEntity.mockImplementation((name: string) =>
    Promise.reject(new Error(`the panel of ${name}`)),
  );
  api.fetchEntityTerms.mockResolvedValue({ terms: [VESSEL, HARBOR, PARTY] });
  api.fetchTermGroundings.mockResolvedValue({
    term_id: 1,
    entity: null,
    groundings: [
      grounding({
        term_id: 1,
        term_name: "vessel",
        table_name: "vessels",
        column_name: "vessel_name",
        role: null,
        key_space: null,
        suggested: { role: "name", key_space: null },
        source: false,
        not_a_source: "role_unconfirmed",
      }),
    ],
    hidden_groundings: 0,
    kinds: [],
    can_create: true,
  });
});

async function openPicker() {
  const user = userEvent.setup();
  render(<EntitiesPage />, { initialEntries: ["/context/entities"] });
  await user.click(await screen.findByTestId("entities-add"));
  await screen.findByTestId("new-entity-terms");
  return user;
}
const rows = () =>
  within(screen.getByTestId("new-entity-terms"))
    .getAllByTestId(/^new-entity-term-\d+$/)
    .map((r) => r.dataset.testid);

describe("+ Entity on the Entities page", () => {
  it("is not shown to a reader who may not make an entity", async () => {
    api.fetchEntities.mockResolvedValue({ can_create: false, entities: [entity("party")] });
    render(<EntitiesPage />, { initialEntries: ["/context/entities"] });
    await screen.findByTestId("entity-row-party");
    expect(screen.queryByTestId("entities-add")).toBeNull();
  });

  it("asks for the term, those that can become an entity first, the others with why and the fix", async () => {
    await openPicker();
    expect(rows()).toEqual(["new-entity-term-1", "new-entity-term-2", "new-entity-term-3"]);
    const vessel = screen.getByTestId("new-entity-term-1");
    expect(vessel).toHaveTextContent("A ship");
    expect(vessel).toHaveTextContent("crm.vessels");
    expect(within(vessel).queryByTestId("new-entity-reason-1")).toBeNull();
    expect(screen.getByTestId("new-entity-reason-2")).toHaveTextContent(
      "Term 'harbor' has no text grounding",
    );
    expect(screen.getByTestId("new-entity-fix-2")).toHaveAttribute(
      "href",
      "/context/ontology?term=2",
    );
    expect(screen.getByTestId("new-entity-reason-3")).toHaveTextContent(
      "An entity named 'party' already exists",
    );
    expect(screen.getByTestId("new-entity-fix-3")).toHaveAttribute(
      "href",
      "/context/entities?entity=party",
    );
    // Tables the reader is not served are counted, never named.
    expect(screen.getByTestId("new-entity-term-3")).toHaveTextContent("2");
  });

  it("does not open the form on a term that cannot become an entity", async () => {
    const user = await openPicker();
    await user.click(screen.getByTestId("new-entity-term-2"));
    expect(screen.queryByTestId("term-entity-form")).toBeNull();
    expect(api.fetchTermGroundings).not.toHaveBeenCalled();
  });

  it("opens Make an entity's form on the term picked, and the entity made in the panel", async () => {
    api.createEntity.mockResolvedValue({ name: "vessel" });
    const user = await openPicker();
    await user.click(screen.getByTestId("new-entity-term-1"));
    await screen.findByTestId("term-entity-form");
    expect(api.fetchTermGroundings).toHaveBeenCalledWith(1);
    expect(await screen.findByTestId("term-entity-role-1.vessel_name")).toHaveValue("Name");
    api.fetchEntities.mockResolvedValue({
      can_create: true,
      entities: [entity("party"), entity("vessel")],
    });
    await user.click(screen.getByTestId("term-entity-submit"));
    expect(api.createEntity).toHaveBeenCalledWith(
      expect.objectContaining({ term_id: 1, kind: "resolved" }),
    );
    await waitFor(() => expect(api.fetchEntity).toHaveBeenCalledWith("vessel"));
    expect(await screen.findByTestId("entity-detail-error-vessel")).toBeInTheDocument();
    expect(screen.queryByTestId("new-entity")).toBeNull();
    expect(screen.getByTestId("entities-add")).toBeInTheDocument();
  });

  it("shows the server's refusal in the form, and goes back to the terms", async () => {
    api.createEntity.mockRejectedValue(new Error("No right in billing"));
    const user = await openPicker();
    await user.click(screen.getByTestId("new-entity-term-1"));
    await screen.findByTestId("term-entity-role-1.vessel_name");
    await user.click(screen.getByTestId("term-entity-submit"));
    expect(await screen.findByText("No right in billing")).toBeInTheDocument();
    await user.click(screen.getByTestId("new-entity-another-term"));
    expect(await screen.findByTestId("new-entity-terms")).toBeInTheDocument();
  });

  it("leads to creating a term with the name typed when none fits", async () => {
    const user = await openPicker();
    expect(screen.getByTestId("new-entity-no-term")).toHaveTextContent(
      "An entity needs a term first.",
    );
    await user.type(screen.getByTestId("new-entity-search"), "cargo hold");
    expect(await screen.findByTestId("new-entity-none")).toBeInTheDocument();
    expect(screen.getByTestId("new-entity-create-term")).toHaveAttribute(
      "href",
      "/context/ontology?panel=terms&newTerm=cargo+hold",
    );
    expect(screen.getByTestId("new-entity-create-term")).toHaveTextContent("cargo hold");
  });

  it("says who may add a term to a reader who may not", async () => {
    auth.capabilities = ["glossary_read"];
    await openPicker();
    expect(screen.queryByTestId("new-entity-create-term")).toBeNull();
    expect(screen.getByTestId("new-entity-no-term")).toHaveTextContent("glossary_rw");
  });

  it("gives the panel to the entity a refused term's link opens, one open before included", async () => {
    const user = userEvent.setup();
    render(<EntitiesPage />, { initialEntries: ["/context/entities?entity=party"] });
    await screen.findByTestId("entity-detail-error-party");
    await user.click(screen.getByTestId("entities-add"));
    await user.click(await screen.findByTestId("new-entity-fix-3"));
    expect(await screen.findByTestId("entity-detail-error-party")).toBeInTheDocument();
    expect(screen.queryByTestId("new-entity")).toBeNull();
  });

  it("finds a term by every text its row shows", async () => {
    render(<NewEntityPanel onPicked={vi.fn()} onCancel={vi.fn()} onMade={vi.fn()} />);
    await screen.findByTestId("new-entity-terms");
    await expectFilterFindsEveryCell(screen.getByTestId("new-entity-search"), () =>
      screen.getByTestId("new-entity-terms"),
    );
  });

  it("reads the terms of the domains in view", async () => {
    navDomains.set(["crm", "sales"], ["sales"]);
    api.fetchEntities.mockResolvedValue({ can_create: true, entities: [] });
    await openPicker();
    expect([...api.fetchEntityTerms.mock.lastCall![0]]).toEqual(["sales"]);
    act(() => navDomains.set(["crm", "sales"], []));
    await waitFor(() => expect(api.fetchEntityTerms).toHaveBeenLastCalledWith(null));
  });

  it("closes the entity open, and a row clicked closes the picker", async () => {
    const user = userEvent.setup();
    render(<EntitiesPage />, { initialEntries: ["/context/entities?entity=party"] });
    await screen.findByTestId("entity-detail-error-party");
    await user.click(screen.getByTestId("entities-add"));
    await screen.findByTestId("new-entity");
    expect(screen.queryByTestId("entity-detail-error-party")).toBeNull();
    await user.click(screen.getByTestId("entity-row-party"));
    expect(await screen.findByTestId("entity-detail-error-party")).toBeInTheDocument();
    expect(screen.queryByTestId("new-entity")).toBeNull();
  });

  it("offers + Entity on an empty list", async () => {
    api.fetchEntities.mockResolvedValue({ can_create: true, entities: [] });
    render(<EntitiesPage />, { initialEntries: ["/context/entities"] });
    const empty = await screen.findByTestId("entities-empty");
    expect(empty.textContent).toContain("No entities yet.");
    await userEvent.setup().click(within(empty).getByTestId("entities-empty-state-action"));
    expect(await screen.findByTestId("new-entity")).toBeInTheDocument();
    expect(screen.queryByTestId("entities-empty")).toBeNull();
  });

  it("names who makes an entity to a reader of an empty list who may not", async () => {
    api.fetchEntities.mockResolvedValue({ can_create: false, entities: [] });
    render(<EntitiesPage />, { initialEntries: ["/context/entities"] });
    expect(await screen.findByTestId("entities-empty-state-reason")).toHaveTextContent(
      "table_registration",
    );
    expect(screen.queryByTestId("entities-empty-state-action")).toBeNull();
  });
});
