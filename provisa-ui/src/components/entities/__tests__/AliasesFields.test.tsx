// Copyright (c) 2026 SimpleIsHard LLC
// Canary: 15e2e2d9-45bf-4a23-9438-7dc3b9568bec
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2281 (amended 2026-12-09, ONE ALIASES SECTION): the edit form's aliases, typed entries and
// alias tables in one list; a negative entry is typed only, and an edit's typed changes are what it
// removes and adds. Amended 2026-12-08 (ALIAS LISTS FROM A PAIR OF COLUMNS; AN ALIAS LIST MAY CARRY
// A SCORE): the edit form's alias lists. The canonical picker offers the readable, published columns
// of business domains; the alias and score pickers only the canonical column's table, the score
// only its numeric columns, and a cutoff only with a score. A held list is sent back as stored, an
// added one by its addresses; one in a domain the editor cannot read is kept, unnamed. Amended
// 2026-12-09: no picker offers a parameterized table's columns.

import { describe, it, expect, vi } from "vitest";
import userEvent from "@testing-library/user-event";
import { screen, within } from "@testing-library/react";
import { renderInForm as render } from "../../../test-utils/render";
import { FormLayout } from "../../form/FormLayout";
import { AliasesFields } from "../AliasesFields";
import type { EntityAlias } from "../../../api/entities";
import { aliasListInput, typedAliasChanges, type AliasListDraft } from "../aliasLists";

const column = (columnName: string, dataType: string) => ({ columnName, dataType });

vi.mock("../../../hooks/useAdminQueries", () => ({
  useTables: () => ({
    tables: [
      {
        id: 4,
        domainId: "crm",
        tableName: "nicknames",
        withdrawn: false,
        columns: [
          column("canon", "varchar"),
          column("nick", "varchar"),
          column("conf", "double precision"),
          column("label", "varchar"),
        ],
      },
      {
        id: 5,
        domainId: "crm",
        tableName: "customers",
        withdrawn: false,
        columns: [column("email", "varchar")],
      },
      // Served by its alias, as its nm column is; its akas column has none.
      {
        id: 8,
        domainId: "crm",
        tableName: "get_akas",
        alias: "known_as",
        withdrawn: false,
        columns: [{ ...column("nm", "varchar"), alias: "name" }, column("akas", "varchar")],
      },
      {
        id: 6,
        domainId: "crm",
        tableName: "gone",
        withdrawn: true,
        columns: [column("old", "varchar")],
      },
      {
        // REQ-2281 (amended 2026-12-09): a parameterized table, its parameter optional.
        id: 7,
        domainId: "crm",
        tableName: "get_user_by_name",
        withdrawn: false,
        columns: [
          column("email", "varchar"),
          column("nickname", "varchar"),
          { ...column("_nf_username", "varchar"), nativeFilterType: "path_param", nativeFilterRequired: false },
        ],
      },
    ],
    loading: false,
    refetch: vi.fn(),
  }),
}));

const HELD: AliasListDraft = {
  table_id: 4,
  canonical_column: "canon",
  alias_column: "nick",
  score_column: "conf",
  cutoff: 0.8,
  hidden: false,
  domain_id: "crm",
  table_name: "nicknames",
  canonical: "crm.nicknames.canon",
  alias: "crm.nicknames.nick",
  score: "crm.nicknames.conf",
  shown: {
    canonical: "crm.nicknames.canon",
    alias: "crm.nicknames.nick",
    score: "crm.nicknames.conf",
  },
};
const HIDDEN: AliasListDraft = {
  table_id: 9,
  canonical_column: "a",
  alias_column: "b",
  score_column: null,
  cutoff: null,
  hidden: true,
};

function renderFields(
  lists: AliasListDraft[],
  onChange = vi.fn(),
  aliases: EntityAlias[] = [],
  onAliasesChange = vi.fn(),
) {
  render(
    <FormLayout>
      <AliasesFields
        aliases={aliases}
        onAliasesChange={onAliasesChange}
        lists={lists}
        onChange={onChange}
      />
    </FormLayout>,
  );
  return onChange;
}

const TYPED: EntityAlias = { alias: "IBM", canonical: "Acme Labs", negative: false, reason: null };

type User = ReturnType<typeof userEvent.setup>;

/** The listbox of the Select ``testId``, opened. */
async function listbox(user: User, testId: string) {
  const input = screen.getByTestId(testId);
  await user.click(input);
  const id = input.getAttribute("aria-controls");
  return within(document.getElementById(id ?? "") as HTMLElement);
}

const options = async (user: User, testId: string) =>
  (await listbox(user, testId)).getAllByRole("option", { hidden: true }).map((o) => o.textContent);

async function choose(user: User, testId: string, name: string) {
  await user.click((await listbox(user, testId)).getByRole("option", { name, hidden: true }));
}

describe("AliasesFields", () => {
  it("lists typed entries and tables in one list, and says so when there are none", () => {
    renderFields([HELD], vi.fn(), [TYPED]);
    const items = within(screen.getByTestId("entity-edit-aliases")).getAllByRole("listitem");
    expect(items).toHaveLength(2);
    expect(items[0].textContent).toBe("IBM matches as Acme Labs");
    expect(items[1].textContent).toContain("crm.nicknames.nick");
  });

  it("says there are no aliases when there are neither entries nor tables", () => {
    renderFields([]);
    expect(screen.getByText("No aliases.")).toBeInTheDocument();
    expect(screen.queryByTestId("entity-edit-aliases")).toBeNull();
  });

  it("adds a negative entry with its reason, typed only, and replaces an alias typed again", async () => {
    const user = userEvent.setup();
    const onAliasesChange = vi.fn();
    renderFields([], vi.fn(), [TYPED], onAliasesChange);
    await user.type(screen.getByTestId("entity-edit-alias-name"), "IBM");
    await choose(user, "entity-edit-alias-kind", "Never matches");
    expect(screen.getByLabelText(/^Reason/)).toBe(screen.getByTestId("entity-edit-alias-other"));
    // REQ-1968: the press checks the empty reason; it marks it and moves focus there.
    await user.click(screen.getByTestId("entity-edit-alias-add"));
    expect(onAliasesChange).not.toHaveBeenCalled();
    expect(screen.getByTestId("entity-edit-alias-other")).toHaveFocus();
    expect(screen.getByTestId("entity-edit-alias-other")).toHaveAttribute("aria-invalid", "true");
    await user.type(screen.getByTestId("entity-edit-alias-other"), "a ticker, not a party");
    await user.click(screen.getByTestId("entity-edit-alias-add"));
    expect(onAliasesChange).toHaveBeenCalledWith([
      { alias: "IBM", canonical: null, negative: true, reason: "a ticker, not a party" },
    ]);
  });

  it("removes a typed entry", async () => {
    const user = userEvent.setup();
    const onAliasesChange = vi.fn();
    renderFields([], vi.fn(), [TYPED], onAliasesChange);
    await user.click(screen.getByTestId("entity-edit-alias-remove-IBM"));
    expect(onAliasesChange).toHaveBeenCalledWith([]);
  });

  it("shows each held list, a list it cannot read unnamed, and removes one", async () => {
    const user = userEvent.setup();
    const onChange = renderFields([HELD, HIDDEN]);
    const held = screen.getByTestId("entity-edit-alias-list-0");
    expect(held.textContent).toContain("crm.nicknames.nick");
    expect(held.textContent).toContain("crm.nicknames.canon");
    expect(held.textContent).toContain("crm.nicknames.conf");
    expect(screen.getByTestId("entity-edit-alias-list-1").textContent).toContain(
      "An alias list in a domain you cannot read",
    );
    await user.click(screen.getByTestId("entity-edit-alias-list-remove-0"));
    expect(onChange).toHaveBeenCalledWith([HIDDEN]);
  });

  it("offers the alias and score of the canonical column's table, and a cutoff only with a score", async () => {
    const user = userEvent.setup();
    const onChange = renderFields([]);
    expect(screen.getByTestId("entity-edit-alias-list-alias")).toBeDisabled();
    expect(screen.getByTestId("entity-edit-alias-list-add")).toBeDisabled();
    const canonicals = await options(user, "entity-edit-alias-list-canonical");
    expect(canonicals).toContain("crm.customers.email");
    expect(canonicals).not.toContain("crm.gone.old");
    await user.keyboard("{Escape}");
    await choose(user, "entity-edit-alias-list-canonical", "crm.nicknames.canon");

    expect(await options(user, "entity-edit-alias-list-alias")).toEqual([
      "crm.nicknames.conf",
      "crm.nicknames.label",
      "crm.nicknames.nick",
    ]);
    await user.keyboard("{Escape}");
    await choose(user, "entity-edit-alias-list-alias", "crm.nicknames.nick");
    expect(screen.getByTestId("entity-edit-alias-list-cutoff")).toBeDisabled();
    expect(await options(user, "entity-edit-alias-list-score")).toEqual(["crm.nicknames.conf"]);
    await user.keyboard("{Escape}");
    await choose(user, "entity-edit-alias-list-score", "crm.nicknames.conf");
    const cutoff = screen.getByTestId("entity-edit-alias-list-cutoff");
    expect(cutoff).not.toBeDisabled();
    await user.type(cutoff, "0.7");
    await user.click(screen.getByTestId("entity-edit-alias-list-add"));
    expect(onChange).toHaveBeenCalledWith([
      {
        added: true,
        canonical: "crm.nicknames.canon",
        alias: "crm.nicknames.nick",
        score: "crm.nicknames.conf",
        cutoff: 0.7,
      },
    ]);
  });

  it("offers no column of a parameterized table (REQ-2281, amended 2026-12-09)", async () => {
    const user = userEvent.setup();
    renderFields([]);
    const canonicals = await options(user, "entity-edit-alias-list-canonical");
    expect(canonicals).toContain("crm.customers.email");
    expect(canonicals.filter((c) => c?.startsWith("crm.get_user_by_name."))).toEqual([]);
  });

  it("adds a list with no score: every row counts", async () => {
    const user = userEvent.setup();
    const onChange = renderFields([HELD]);
    await choose(user, "entity-edit-alias-list-canonical", "crm.nicknames.label");
    await choose(user, "entity-edit-alias-list-alias", "crm.nicknames.nick");
    await user.click(screen.getByTestId("entity-edit-alias-list-add"));
    expect(onChange).toHaveBeenCalledWith([
      HELD,
      {
        added: true,
        canonical: "crm.nicknames.label",
        alias: "crm.nicknames.nick",
        score: null,
        cutoff: null,
      },
    ]);
  });

  it("shows columns by the names SQL serves them by, and sends their addresses", async () => {
    const user = userEvent.setup();
    const added = {
      added: true as const,
      canonical: "crm.get_akas.nm",
      alias: "crm.get_akas.akas",
      score: null,
      cutoff: null,
    };
    const onChange = renderFields([added]);
    expect(screen.getByTestId("entity-edit-alias-list-0").textContent).toContain(
      "crm.known_as.akas matches as crm.known_as.name",
    );
    await choose(user, "entity-edit-alias-list-canonical", "crm.known_as.name");
    await choose(user, "entity-edit-alias-list-alias", "crm.known_as.akas");
    await user.click(screen.getByTestId("entity-edit-alias-list-add"));
    expect(onChange).toHaveBeenCalledWith([added, added]);
  });
});

describe("typedAliasChanges", () => {
  it("removes what is no longer held as it was and adds what is new", () => {
    const never: EntityAlias = { alias: "x", canonical: null, negative: true, reason: "r" };
    const changed: EntityAlias = { ...TYPED, canonical: "IBM Corporation" };
    expect(typedAliasChanges([TYPED, never], [never, changed])).toEqual({
      removed: ["IBM"],
      added: [{ alias: "IBM", canonical: "IBM Corporation" }],
    });
    expect(typedAliasChanges([TYPED], [TYPED])).toEqual({ removed: [], added: [] });
    expect(typedAliasChanges([], [never])).toEqual({
      removed: [],
      added: [{ alias: "x", negative: true, reason: "r" }],
    });
  });
});

describe("aliasListInput", () => {
  it("sends a held list as stored and an added one by its addresses", () => {
    expect(aliasListInput(HELD)).toEqual({
      table_id: 4,
      canonical_column: "canon",
      alias_column: "nick",
      score_column: "conf",
      cutoff: 0.8,
    });
    expect(aliasListInput(HIDDEN)).toEqual({
      table_id: 9,
      canonical_column: "a",
      alias_column: "b",
      score_column: null,
      cutoff: null,
    });
    expect(
      aliasListInput({
        added: true,
        canonical: "crm.nicknames.canon",
        alias: "crm.nicknames.nick",
        score: null,
        cutoff: null,
      }),
    ).toEqual({
      canonical: "crm.nicknames.canon",
      alias: "crm.nicknames.nick",
      score: null,
      cutoff: null,
    });
  });
});
