// Copyright (c) 2026 SimpleIsHard LLC
// Canary: 5a7e3c91-0b2d-4f68-9c14-d8e2f6a0b357
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2281 (amended 2026-12-01): a term's panel on the Ontology page offers Make an entity to a
// holder of table registration in the Entities domain, and Open entity once the term is one.
// Asserted here: Open entity opens the entity's panel; Make an entity lists the term's groundings
// at their confirmed or suggested roles, sends the roles confirmed as the entity's sources, opens
// the new entity, and shows the server's reason when the term has no name or identifier grounding;
// a caller without the right sees neither.

import { describe, it, expect, vi, beforeEach } from "vitest";
import { render, screen, within } from "../../../test-utils/render";
import userEvent from "@testing-library/user-event";
import type { GlossaryTermDetail } from "../../../api/glossary";
import type { TermGrounding } from "../../../api/entities";

const auth = vi.hoisted(() => ({ capabilities: ["glossary_read"], role: { id: "analyst" } }));
vi.mock("../../../context/AuthContext", () => ({ useAuth: () => auth }));

const navigate = vi.hoisted(() => vi.fn());
vi.mock("react-router-dom", async (importOriginal) => ({
  ...(await importOriginal<typeof import("react-router-dom")>()),
  useNavigate: () => navigate,
}));

const api = vi.hoisted(() => ({ fetchTermGroundings: vi.fn(), createEntity: vi.fn() }));
vi.mock("../../../api/entities", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../../../api/entities")>()),
  ...api,
}));

import { TermEntityAction } from "../TermEntityAction";

const TERM = { id: 7, name: "party", entity: null, can_make_entity: true } as GlossaryTermDetail;

const grounding = (over: Partial<TermGrounding>): TermGrounding => ({
  term_id: 7,
  term_name: "party",
  domain_id: "crm",
  table_id: 1,
  table_name: "customers",
  column_name: "email",
  data_type: "varchar",
  role: null,
  key_space: null,
  survivorship: null,
  suggested: { role: "identifier", key_space: "email_address" },
  source: false,
  not_a_source: "role_unconfirmed",
  ...over,
});

const EMAIL = grounding({});
const ID = grounding({
  column_name: "id",
  data_type: "integer",
  suggested: { role: "surrogate", key_space: "customers.id" },
});
const NAME = grounding({
  column_name: "full_name",
  role: "name",
  suggested: { role: "name", key_space: null },
  source: true,
  not_a_source: null,
});

beforeEach(() => {
  vi.clearAllMocks();
  api.fetchTermGroundings.mockResolvedValue({
    term_id: 7,
    entity: null,
    groundings: [EMAIL, ID, NAME],
    hidden_groundings: 1,
    can_create: true,
  });
});

describe("TermEntityAction", () => {
  it("opens the term's entity", async () => {
    render(<TermEntityAction term={{ ...TERM, entity: "party", can_make_entity: false }} />);
    await userEvent.click(screen.getByTestId("term-open-entity"));
    expect(navigate).toHaveBeenCalledWith("/context/entities?entity=party");
    expect(screen.queryByTestId("term-make-entity")).toBeNull();
  });

  it("offers nothing to a caller who may not make an entity", () => {
    render(<TermEntityAction term={{ ...TERM, can_make_entity: false }} />);
    expect(screen.queryByTestId("term-make-entity")).toBeNull();
    expect(screen.queryByTestId("term-open-entity")).toBeNull();
  });

  it("makes the entity from the term's groundings at their suggested or confirmed roles", async () => {
    api.createEntity.mockResolvedValue({ name: "party" });
    const user = userEvent.setup();
    render(<TermEntityAction term={TERM} />);
    await user.click(screen.getByTestId("term-make-entity"));
    const form = await screen.findByTestId("term-entity-form");
    expect(api.fetchTermGroundings).toHaveBeenCalledWith(7);
    expect(within(form).getByTestId("term-entity-role-1.email")).toHaveValue("Identifier");
    expect(within(form).getByTestId("term-entity-key-space-1.email")).toHaveValue("email_address");
    expect(within(form).getByTestId("term-entity-role-1.id")).toHaveValue("Surrogate");
    expect(within(form).getByTestId("term-entity-role-1.full_name")).toHaveValue("Name");
    expect(within(form).getByTestId("term-entity-hidden")).toBeInTheDocument();
    // The surrogate is left out: it is not a source.
    const role = within(form).getByTestId("term-entity-role-1.id");
    await user.click(role);
    const listbox = document.getElementById(role.getAttribute("aria-controls") ?? "");
    await user.click(
      within(listbox as HTMLElement).getByRole("option", { name: "Not a source", hidden: true }),
    );
    await user.click(screen.getByTestId("term-entity-submit"));
    expect(api.createEntity).toHaveBeenCalledWith({
      term_id: 7,
      sources: [
        {
          table_id: 1,
          column_name: "email",
          role: "identifier",
          key_space: "email_address",
          survivorship: null,
        },
        {
          table_id: 1,
          column_name: "full_name",
          role: "name",
          key_space: null,
          survivorship: null,
        },
      ],
    });
    expect(navigate).toHaveBeenCalledWith("/context/entities?entity=party");
  });

  it("shows the server's reason when the term has no name or identifier grounding", async () => {
    api.createEntity.mockRejectedValue(
      new Error("Term 'party' has no name or identifier grounding to make an entity of"),
    );
    const user = userEvent.setup();
    render(<TermEntityAction term={TERM} />);
    await user.click(screen.getByTestId("term-make-entity"));
    await screen.findByTestId("term-entity-role-1.email");
    await user.click(screen.getByTestId("term-entity-submit"));
    expect(
      await screen.findByText(
        "Term 'party' has no name or identifier grounding to make an entity of",
      ),
    ).toBeInTheDocument();
    expect(navigate).not.toHaveBeenCalled();
  });
});
