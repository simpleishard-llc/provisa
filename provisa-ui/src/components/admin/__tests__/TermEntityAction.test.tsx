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
// a caller without the right sees neither. Amended 2026-12-02: there is no surrogate role; an
// integer key column is offered no role (it locates its table's rows) and starts as not a source;
// another integer column is offered Attribute, and Identifier only with a numeric code kind; an
// identifier's kind is picked from the known kinds, near matches first, or created normalized; a
// foreign key is shown read-only as referencing the entity through its relationship. Amended
// 2026-12-03: a text column may be an alias column stating the separator its values are split on;
// an array column is an alias column read one alias per element, with no separator. Amended
// 2026-12-03 (keyed entities): a table's key is offered the authoritative key, and choosing it
// makes a keyed entity with no name or identifier grounding.

import { describe, it, expect, vi, beforeEach } from "vitest";
import { render, screen, waitFor, within } from "../../../test-utils/render";
import userEvent from "@testing-library/user-event";
import type { GlossaryTermDetail } from "../../../api/glossary";
import type { IdentifierKind, TermGrounding } from "../../../api/entities";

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
  alias: null,
  column_alias: null,
  data_type: "varchar",
  integer: false,
  text: true,
  value_kind: false,
  key: false,
  role: null,
  key_space: null,
  separator: null,
  text_array: false,
  suggested: { role: "identifier", key_space: "email_address" },
  source: false,
  not_a_source: "role_unconfirmed",
  attribute: false,
  references: null,
  ...over,
});

const EMAIL = grounding({});
const ID = grounding({
  column_name: "id",
  data_type: "integer",
  integer: true,
  text: false,
  key: true,
  suggested: null,
});
const HEADCOUNT = grounding({
  column_name: "headcount",
  data_type: "integer",
  integer: true,
  text: false,
  suggested: null,
});
const NAME = grounding({
  column_name: "full_name",
  role: "name",
  suggested: { role: "name", key_space: null },
  source: true,
  not_a_source: null,
});

const TEXT_KINDS: IdentifierKind[] = [
  { id: "email_address", label: "Email address", numeric: false },
  { id: "lei", label: "lei", numeric: false },
  { id: "tax_ident", label: "Tax identifier", numeric: false },
];
const SSN: IdentifierKind = { id: "us_ssn", label: "US SSN", numeric: true };

const listing = (groundings: TermGrounding[], kinds: IdentifierKind[] = TEXT_KINDS) => ({
  term_id: 7,
  entity: null,
  groundings,
  hidden_groundings: 1,
  kinds,
  can_create: true,
});

/** The options of the open dropdown of ``input``, in order. */
async function options(user: ReturnType<typeof userEvent.setup>, input: HTMLElement) {
  await user.click(input);
  const listbox = document.getElementById(input.getAttribute("aria-controls") ?? "");
  expect(listbox).not.toBeNull();
  return within(listbox as HTMLElement).getAllByRole("option", { hidden: true });
}

beforeEach(() => {
  vi.clearAllMocks();
  api.fetchTermGroundings.mockResolvedValue(listing([EMAIL, ID, NAME]));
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
    expect(within(form).getByTestId("term-entity-kind-1.email")).toHaveValue("email_address");
    // The integer key is suggested no role: it only locates its table's rows, so it starts
    // undecided (REQ-2281 amended 2026-12-08) and is left out.
    expect(within(form).getByTestId("term-entity-role-1.id")).toHaveValue("Undecided");
    expect(within(form).queryByTestId("term-entity-kind-1.id")).toBeNull();
    expect(within(form).getByTestId("term-entity-role-1.full_name")).toHaveValue("Name");
    expect(within(form).getByTestId("term-entity-hidden")).toBeInTheDocument();
    await user.click(screen.getByTestId("term-entity-submit"));
    expect(api.createEntity).toHaveBeenCalledWith({
      term_id: 7,
      kind: "resolved",
      sources: [
        {
          table_id: 1,
          column_name: "email",
          role: "identifier",
          key_space: "email_address",
          separator: null,
        },
        {
          table_id: 1,
          column_name: "full_name",
          role: "name",
          key_space: null,
          separator: null,
        },
      ],
    });
    expect(navigate).toHaveBeenCalledWith("/context/entities?entity=party");
  });

  it("asks for the rules of an identifier kind the requirement states none for, and blocks Save until picked", async () => {
    // REQ-2281: only lei and email_address have stated rules; e164_phone's are the entity's.
    api.createEntity.mockResolvedValue({ name: "party" });
    const PHONE = grounding({
      column_name: "phone",
      suggested: { role: "identifier", key_space: "e164_phone" },
    });
    api.fetchTermGroundings.mockResolvedValue(listing([EMAIL, PHONE]));
    const user = userEvent.setup();
    render(<TermEntityAction term={TERM} />);
    await user.click(screen.getByTestId("term-make-entity"));
    const form = await screen.findByTestId("term-entity-form");
    expect(
      await within(form).findByTestId("term-entity-kind-rules-e164_phone"),
    ).toBeInTheDocument();
    // email_address keeps the requirement's rules: it is not asked for.
    expect(within(form).queryByTestId("term-entity-kind-rules-email_address")).toBeNull();
    await user.click(screen.getByTestId("term-entity-submit"));
    expect(api.createEntity).not.toHaveBeenCalled();
    const rules = within(form).getByRole("combobox", { name: "e164_phone rules" });
    expect(rules).toHaveAttribute("aria-invalid", "true");
    await user.click(rules);
    await user.click(screen.getByRole("option", { name: "Phone number (E.164)", hidden: true }));
    await user.click(screen.getByTestId("term-entity-submit"));
    expect(api.createEntity).toHaveBeenCalledWith(
      expect.objectContaining({
        normalization: { identifier: { e164_phone: ["e164"] } },
      }),
    );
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

  // REQ-2281 (amended 2026-12-16): a library table is no grounding the dialog lists, and the
  // server's refusal of a term grounded only on one is shown by name.
  it("shows the server's reason when the term's only grounding is a library table", async () => {
    const reason =
      "Term 'beneficial owner' is grounded only on library tables (crm_library_sections): they " +
      "hold no records of it, so it cannot be an entity. Ground it to a table that holds its " +
      "records first";
    api.fetchTermGroundings.mockResolvedValue({ ...listing([]), hidden_groundings: 0 });
    api.createEntity.mockRejectedValue(new Error(reason));
    const user = userEvent.setup();
    render(<TermEntityAction term={TERM} />);
    await user.click(screen.getByTestId("term-make-entity"));
    await waitFor(() => expect(screen.getByTestId("term-entity-submit")).toBeEnabled());
    await user.click(screen.getByTestId("term-entity-submit"));
    expect(await screen.findByText(reason)).toBeInTheDocument();
    expect(navigate).not.toHaveBeenCalled();
  });

  it("offers no surrogate, and an integer key column only the authoritative key", async () => {
    const user = userEvent.setup();
    render(<TermEntityAction term={TERM} />);
    await user.click(screen.getByTestId("term-make-entity"));
    const email = await screen.findByTestId("term-entity-role-1.email");
    expect((await options(user, email)).map((o) => o.textContent)).toEqual([
      "Name",
      "Identifier",
      "Alias",
      "Undecided",
      "Leave out",
    ]);
    const role = screen.getByTestId("term-entity-role-1.id");
    expect((await options(user, role)).map((o) => o.textContent)).toEqual([
      "Authoritative key",
      "Undecided",
      "Leave out",
    ]);
    // Maintainer 2026-12-09 (REQ-2281): the explanation is behind the field's (?), not inline.
    const keyLocates =
      "A key of its table: it locates the table's rows. As the authoritative key it makes the entity keyed, one entity record per row.";
    expect(screen.getByRole("img", { name: keyLocates })).toBeInTheDocument();
    expect(screen.queryByText(keyLocates)).toBeNull();
  });

  it("makes a keyed entity from the authoritative key alone, with no name or identifier", async () => {
    // REQ-2281 (amended 2026-12-03): an inquiry has no name; its table's key is its identity.
    api.createEntity.mockResolvedValue({ name: "inquiry" });
    const INQUIRY_ID = grounding({
      term_name: "inquiry",
      table_name: "inquiries",
      column_name: "id",
      data_type: "bigint",
      integer: true,
      key: true,
      suggested: null,
    });
    api.fetchTermGroundings.mockResolvedValue(listing([INQUIRY_ID]));
    const user = userEvent.setup();
    render(<TermEntityAction term={{ ...TERM, name: "inquiry" }} />);
    await user.click(screen.getByTestId("term-make-entity"));
    const role = await screen.findByTestId("term-entity-role-1.id");
    const offered = await options(user, role);
    await user.click(offered.find((o) => o.textContent === "Authoritative key") as HTMLElement);
    expect(screen.getByTestId("term-entity-role-1.id")).toHaveValue("Authoritative key");
    expect(screen.queryByTestId("term-entity-kind-1.id")).toBeNull();
    await user.click(screen.getByTestId("term-entity-submit"));
    expect(api.createEntity).toHaveBeenCalledWith({
      term_id: 7,
      kind: "keyed",
      sources: [
        {
          table_id: 1,
          column_name: "id",
          role: "key",
          key_space: null,
          separator: null,
        },
      ],
    });
    expect(navigate).toHaveBeenCalledWith("/context/entities?entity=inquiry");
  });

  it("offers a text key column the authoritative key beside the other roles", async () => {
    const CODE = grounding({ column_name: "code", key: true });
    api.fetchTermGroundings.mockResolvedValue(listing([CODE]));
    const user = userEvent.setup();
    render(<TermEntityAction term={TERM} />);
    await user.click(screen.getByTestId("term-make-entity"));
    const role = await screen.findByTestId("term-entity-role-1.code");
    expect((await options(user, role)).map((o) => o.textContent)).toEqual([
      "Name",
      "Identifier",
      "Alias",
      "Authoritative key",
      "Undecided",
      "Leave out",
    ]);
  });

  it("does not list another integer column while no numeric code kind exists", async () => {
    // REQ-2281 (amended 2026-12-10, ONLY COLUMNS THAT TAKE A ROLE): with no numeric code kind an
    // integer column can take no role, so Make an entity does not list it.
    api.fetchTermGroundings.mockResolvedValue(listing([NAME, HEADCOUNT]));
    const user = userEvent.setup();
    render(<TermEntityAction term={TERM} />);
    await user.click(screen.getByTestId("term-make-entity"));
    expect(await screen.findByTestId("term-entity-role-1.full_name")).toBeInTheDocument();
    expect(screen.queryByTestId("term-entity-grounding-1.headcount")).toBeNull();
  });

  it("lists only the columns that can take a role: no number, date, time, timestamp or boolean column", async () => {
    // REQ-2281 (amended 2026-12-10): such a column reaches the entity as an attribute through its
    // term, so it is not listed and never offered Identifier; its table's key still is listed.
    const typed = (column_name: string, data_type: string, over: Partial<TermGrounding> = {}) =>
      grounding({
        column_name,
        data_type,
        text: false,
        value_kind: data_type !== "boolean",
        suggested: null,
        ...over,
      });
    api.fetchTermGroundings.mockResolvedValue(
      listing(
        [
          NAME,
          typed("born", "date"),
          typed("balance", "numeric(10,2)"),
          typed("opened", "time"),
          typed("seen_at", "timestamp"),
          typed("active", "boolean"),
          typed("as_of", "date", { key: true }),
        ],
        [...TEXT_KINDS, SSN],
      ),
    );
    const user = userEvent.setup();
    render(<TermEntityAction term={TERM} />);
    await user.click(screen.getByTestId("term-make-entity"));
    const form = await screen.findByTestId("term-entity-form");
    await screen.findByTestId("term-entity-role-1.full_name");
    for (const column of ["born", "balance", "opened", "seen_at", "active"]) {
      expect(within(form).queryByTestId(`term-entity-grounding-1.${column}`)).toBeNull();
    }
    const key = within(form).getByTestId("term-entity-role-1.as_of");
    expect((await options(user, key)).map((o) => o.textContent)).toEqual([
      "Authoritative key",
      "Undecided",
      "Leave out",
    ]);
  });

  it("offers an integer column an identifier of a numeric code kind only", async () => {
    api.fetchTermGroundings.mockResolvedValue(listing([HEADCOUNT], [...TEXT_KINDS, SSN]));
    const user = userEvent.setup();
    render(<TermEntityAction term={TERM} />);
    await user.click(screen.getByTestId("term-make-entity"));
    const role = await screen.findByTestId("term-entity-role-1.headcount");
    const offered = await options(user, role);
    expect(offered.map((o) => o.textContent)).toEqual(["Identifier", "Undecided", "Leave out"]);
    await user.click(offered[0]);
    const kind = await screen.findByTestId("term-entity-kind-1.headcount");
    expect((await options(user, kind)).map((o) => o.textContent)).toEqual(["us_ssn US SSN"]);
  });

  it("picks an identifier's kind near matches first, or creates one normalized", async () => {
    api.createEntity.mockResolvedValue({ name: "party" });
    const TAX = grounding({
      column_name: "tax",
      suggested: { role: "identifier", key_space: null },
    });
    api.fetchTermGroundings.mockResolvedValue(listing([TAX]));
    const user = userEvent.setup();
    render(<TermEntityAction term={TERM} />);
    await user.click(screen.getByTestId("term-make-entity"));
    const kind = await screen.findByTestId("term-entity-kind-1.tax");
    expect(kind).toHaveValue("");
    await user.type(kind, "Tax Idnt");
    const offered = await options(user, kind);
    // The near match first, then the typed kind, normalized, to create.
    expect(offered.map((o) => o.textContent)).toEqual([
      "tax_ident Tax identifier",
      "Create kind tax_idnt",
    ]);
    await user.click(offered[1]);
    // REQ-2281: a kind the requirement states no rules for asks for the entity's own.
    await user.click(screen.getByRole("combobox", { name: "tax_idnt rules" }));
    await user.click(screen.getByRole("option", { name: "Digits only", hidden: true }));
    await user.click(screen.getByTestId("term-entity-submit"));
    expect(api.createEntity).toHaveBeenCalledWith({
      term_id: 7,
      kind: "resolved",
      sources: [
        {
          table_id: 1,
          column_name: "tax",
          role: "identifier",
          key_space: "tax_idnt",
          separator: null,
        },
      ],
      normalization: { identifier: { tax_idnt: ["digits_only"] } },
    });
  });

  it("does not list a foreign key: the entity's page shows it under Referenced by", async () => {
    // REQ-2281 (amended 2026-12-10): a foreign-key column takes no role, so it is not listed.
    api.createEntity.mockResolvedValue({ name: "party" });
    const FK = grounding({
      table_id: 2,
      table_name: "orders",
      column_name: "customer_id",
      data_type: "integer",
      integer: true,
      text: false,
      suggested: null,
      not_a_source: "foreign_key",
      references: {
        entity: "party",
        relationship: "orders-customers",
        table_name: "customers",
        column_name: "id",
        alias: null,
        column_alias: null,
        table_id: 1,
      },
    });
    api.fetchTermGroundings.mockResolvedValue(listing([NAME, FK]));
    const user = userEvent.setup();
    render(<TermEntityAction term={TERM} />);
    await user.click(screen.getByTestId("term-make-entity"));
    await screen.findByTestId("term-entity-role-1.full_name");
    expect(screen.queryByTestId("term-entity-grounding-2.customer_id")).toBeNull();
    expect(screen.queryByTestId("term-entity-references-2.customer_id")).toBeNull();
    await user.click(screen.getByTestId("term-entity-submit"));
    expect(api.createEntity).toHaveBeenCalledWith({
      term_id: 7,
      kind: "resolved",
      sources: [
        {
          table_id: 1,
          column_name: "full_name",
          role: "name",
          key_space: null,
          separator: null,
        },
      ],
    });
  });

  it("starts a withdrawn column at Not a source despite its suggestion and keeps it withdrawn", async () => {
    // REQ-2281 (amended 2026-12-08, NOT A SOURCE IS KEPT): a withdrawal is never re-grounded.
    api.createEntity.mockResolvedValue({ name: "party" });
    const WITHDRAWN = grounding({ not_a_source: "withdrawn" });
    api.fetchTermGroundings.mockResolvedValue(listing([WITHDRAWN, NAME]));
    const user = userEvent.setup();
    render(<TermEntityAction term={TERM} />);
    await user.click(screen.getByTestId("term-make-entity"));
    expect(await screen.findByTestId("term-entity-role-1.email")).toHaveValue("Leave out");
    await user.click(screen.getByTestId("term-entity-submit"));
    expect(api.createEntity).toHaveBeenCalledWith({
      term_id: 7,
      kind: "resolved",
      sources: [
        {
          table_id: 1,
          column_name: "full_name",
          role: "name",
          key_space: null,
          separator: null,
        },
      ],
      not_sources: [{ table_id: 1, column_name: "email" }],
    });
  });

  it("makes a column left out an attribute, and sends nothing for one that is one already", async () => {
    // REQ-2281 (amended 2026-12-27, ATTRIBUTE IS A CHOICE).
    api.createEntity.mockResolvedValue({ name: "party" });
    const none = { role: null, key_space: null, suggested: null, source: false, attribute: true };
    const LEFT_OUT = grounding({ ...none, not_a_source: "withdrawn" });
    const KEPT = grounding({ ...none, column_name: "city", not_a_source: "role_unconfirmed" });
    api.fetchTermGroundings.mockResolvedValue(listing([LEFT_OUT, KEPT, NAME]));
    const user = userEvent.setup();
    render(<TermEntityAction term={TERM} />);
    await user.click(screen.getByTestId("term-make-entity"));
    const kept = "Attribute (value kept, not matched)";
    const email = await screen.findByTestId("term-entity-role-1.email");
    expect(email).toHaveValue("Leave out");
    expect(screen.getByTestId("term-entity-role-1.city")).toHaveValue(kept);
    const offered = await options(user, email);
    await user.click(offered.find((o) => o.textContent === kept) as HTMLElement);
    await user.click(screen.getByTestId("term-entity-submit"));
    const { sources, not_sources } = api.createEntity.mock.calls[0][0];
    expect(sources).toContainEqual({
      table_id: 1,
      column_name: "email",
      role: "attribute",
      key_space: null,
      separator: null,
    });
    expect(sources).toHaveLength(2);
    expect(not_sources).toBeUndefined();
  });

  it("records a column set Not a source as withdrawn with the entity, and sends no undecided column", async () => {
    // Maintainer 2026-12-11 (REQ-2281, amended 2026-12-08, NOT A SOURCE IS KEPT): Not a source
    // chosen while making the entity is recorded as withdrawn in the same create; undecided stays
    // unrecorded.
    api.createEntity.mockResolvedValue({ name: "party" });
    const user = userEvent.setup();
    render(<TermEntityAction term={TERM} />);
    await user.click(screen.getByTestId("term-make-entity"));
    const email = await screen.findByTestId("term-entity-role-1.email");
    const offered = await options(user, email);
    await user.click(offered.find((o) => o.textContent === "Leave out") as HTMLElement);
    expect(screen.getByTestId("term-entity-role-1.email")).toHaveValue("Leave out");
    expect(screen.getByTestId("term-entity-role-1.id")).toHaveValue("Undecided");
    await user.click(screen.getByTestId("term-entity-submit"));
    expect(api.createEntity).toHaveBeenCalledWith({
      term_id: 7,
      kind: "resolved",
      sources: [
        {
          table_id: 1,
          column_name: "full_name",
          role: "name",
          key_space: null,
          separator: null,
        },
      ],
      not_sources: [{ table_id: 1, column_name: "email" }],
    });
  });

  it("makes a text column an alias column split on the separator typed", async () => {
    api.createEntity.mockResolvedValue({ name: "party" });
    const AKA = grounding({
      column_name: "aka",
      suggested: { role: "name", key_space: null },
    });
    api.fetchTermGroundings.mockResolvedValue(listing([NAME, AKA]));
    const user = userEvent.setup();
    render(<TermEntityAction term={TERM} />);
    await user.click(screen.getByTestId("term-make-entity"));
    const role = await screen.findByTestId("term-entity-role-1.aka");
    const offered = await options(user, role);
    expect(offered.map((o) => o.textContent)).toContain("Alias");
    await user.click(offered.find((o) => o.textContent === "Alias") as HTMLElement);
    expect(screen.queryByTestId("term-entity-alias-list-1.aka")).toBeNull();
    const separator = screen.getByTestId("term-entity-separator-1.aka");
    expect(separator).toHaveValue("");
    await user.type(separator, "; ");
    await user.click(screen.getByTestId("term-entity-submit"));
    expect(api.createEntity).toHaveBeenCalledWith({
      term_id: 7,
      kind: "resolved",
      sources: [
        {
          table_id: 1,
          column_name: "full_name",
          role: "name",
          key_space: null,
          separator: null,
        },
        // The separator is a literal, sent as typed.
        {
          table_id: 1,
          column_name: "aka",
          role: "alias",
          key_space: null,
          separator: "; ",
        },
      ],
    });
  });

  it("reads an array column as a list of aliases with no separator", async () => {
    api.createEntity.mockResolvedValue({ name: "party" });
    const AKAS = grounding({
      column_name: "akas",
      data_type: "text[]",
      text_array: true,
      role: "alias",
      suggested: { role: "name", key_space: null },
    });
    api.fetchTermGroundings.mockResolvedValue(listing([NAME, AKAS]));
    const user = userEvent.setup();
    render(<TermEntityAction term={TERM} />);
    await user.click(screen.getByTestId("term-make-entity"));
    expect(await screen.findByTestId("term-entity-role-1.akas")).toHaveValue("Alias");
    expect(screen.getByTestId("term-entity-alias-list-1.akas")).toHaveValue(
      "A list: one alias per element",
    );
    expect(screen.queryByTestId("term-entity-separator-1.akas")).toBeNull();
    await user.click(screen.getByTestId("term-entity-submit"));
    expect(api.createEntity).toHaveBeenCalledWith({
      term_id: 7,
      kind: "resolved",
      sources: [
        {
          table_id: 1,
          column_name: "full_name",
          role: "name",
          key_space: null,
          separator: null,
        },
        {
          table_id: 1,
          column_name: "akas",
          role: "alias",
          key_space: null,
          separator: null,
        },
      ],
    });
  });
});
