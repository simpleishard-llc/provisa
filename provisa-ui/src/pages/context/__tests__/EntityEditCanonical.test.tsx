// Copyright (c) 2026 Kenneth Stott
// Canary: 2520bff9-dca5-42f0-ad71-1e1c37939466
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.

// REQ-2281: the edit form offers canonical sources by the roles as chosen in it, so one save both
// sets a column's role and makes it canonical.

import { beforeEach, expect, it, vi } from "vitest";
import userEvent from "@testing-library/user-event";
import { render, screen, waitFor, within } from "../../../test-utils/render";
import type { EntityDetail, TermGrounding } from "../../../api/entities";

const api = vi.hoisted(() => ({
  updateEntity: vi.fn(),
  confirmGroundingRole: vi.fn(),
  withdrawGroundingRole: vi.fn(),
}));
vi.mock("../../../api/entities", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../../../api/entities")>()),
  ...api,
}));

import { EntityEditForm } from "../EntityEditForm";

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

const FULL_NAME: TermGrounding = {
  ...EMAIL,
  column_name: "full_name",
  role: null,
  key_space: null,
  suggested: null,
  source: false,
  not_a_source: "role_unconfirmed",
  attribute: true,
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
  can_edit: true,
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
  groundings: [EMAIL, FULL_NAME],
  hidden_groundings: 0,
  kinds: [{ id: "email_address", label: "Email address", numeric: false }],
  aliases: [],
  alias_lists: [],
  exclusions: [],
};

const CANONICAL = { name: "Canonical sources" };
const EMAIL_PLACE = { table_id: 1, column_name: "email" };
const NAME_PLACE = { table_id: 1, column_name: "full_name" };
/** Picks ``name`` in the list ``box`` opens; jsdom lays nothing out, so an open list reads hidden. */
async function pick(box: HTMLElement, name: RegExp) {
  await userEvent.click(box);
  const list = document.getElementById(box.getAttribute("aria-controls") ?? "");
  await userEvent.click(within(list!).getByRole("option", { name, hidden: true }));
}
const chosen = () => api.updateEntity.mock.lastCall![1].canonical;

async function setRole(column: string, role: RegExp) {
  await pick(screen.getByTestId(`entity-edit-role-1.${column}`), role);
}
const edit = (entity: EntityDetail = PARTY) =>
  render(<EntityEditForm entity={entity} onCancel={vi.fn()} onSaved={vi.fn()} />);
const save = async () => {
  await userEvent.click(screen.getByTestId("entity-edit-submit"));
  await waitFor(() => expect(api.updateEntity).toHaveBeenCalled());
};

beforeEach(() => {
  vi.clearAllMocks();
  api.updateEntity.mockResolvedValue({});
  api.confirmGroundingRole.mockResolvedValue({});
  api.withdrawGroundingRole.mockResolvedValue({});
});

it("makes a column canonical in the save that gives it its role", async () => {
  edit();
  await setRole("full_name", /^Name$/);
  await pick(screen.getByRole("combobox", CANONICAL), /full_name/);
  await save();
  expect(api.confirmGroundingRole.mock.invocationCallOrder[0]).toBeLessThan(
    api.updateEntity.mock.invocationCallOrder[0],
  );
  expect(chosen()).toEqual([EMAIL_PLACE, NAME_PLACE]);
});

it("leaves out a column whose role was taken away", async () => {
  edit();
  await setRole("email", /^Leave out$/);
  await save();
  expect(chosen()).toEqual([]);
});

it("leaves out a column whose new role waits for approval", async () => {
  api.confirmGroundingRole.mockResolvedValue({ requested: 4 });
  edit();
  await setRole("full_name", /^Name$/);
  await pick(screen.getByRole("combobox", CANONICAL), /full_name/);
  await save();
  expect(chosen()).toEqual([EMAIL_PLACE]);
});

it("names a keyed entity's authoritative key", async () => {
  const key: TermGrounding = { ...EMAIL, key: true, role: "key", key_space: null };
  edit({ ...PARTY, kind: "keyed", groundings: [key] });
  expect(screen.queryByText("1.email")).not.toBeInTheDocument();
  await save();
  expect(chosen()).toEqual([EMAIL_PLACE]);
});
