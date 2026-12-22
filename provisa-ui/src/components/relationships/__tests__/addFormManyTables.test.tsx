// Copyright (c) 2026 Kenneth Stott
// Canary: e08173b6-8e9b-48df-9cfc-0982c582fcae
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2367 in the add form: its table, resolver and command pickers list every one the model
// holds, past the dropdown limit, so each is typed into to narrow it. A table beyond the first
// DROPDOWN_LIMIT is reached by typing part of its name.

import { describe, expect, it, vi } from "vitest";
import userEvent from "@testing-library/user-event";
import { render, screen, waitFor, within } from "../../../test-utils/render";
import type { TrackedFunction } from "../../../api/actions";
import type { ListedTable } from "../../../types/admin";
import { DROPDOWN_LIMIT } from "../../Select";
import { AddRelationshipForm } from "../AddRelationshipForm";
import { EMPTY_FORM, type RelForm } from "../relationship-types";

const tables = Array.from(
  { length: DROPDOWN_LIMIT + 50 },
  (_, i) =>
    ({
      tableName: `t_${String(i).padStart(3, "0")}`,
      alias: null,
      columns: [],
    }) as unknown as ListedTable,
);
const last = "t_149";

function tracked(name: string): TrackedFunction {
  return {
    name,
    sourceId: "ledger",
    schemaName: "code",
    functionName: name,
    returns: "",
    arguments: [
      { name: "a", type: "String", argKind: "table_ref" },
      { name: "b", type: "String", argKind: "table_ref" },
    ],
    visibleTo: [],
    domainId: "fx",
    description: null,
    kind: "query",
    implKind: "code_command",
    outputColumns: [{ name: "a_id", type: "bigint" }],
  } as TrackedFunction;
}

const functions = Array.from({ length: DROPDOWN_LIMIT + 50 }, (_, i) =>
  tracked(`f_${String(i).padStart(3, "0")}`),
);

function renderForm(form: Partial<RelForm>, setForm = vi.fn()) {
  render(
    <AddRelationshipForm
      form={{ ...EMPTY_FORM, ...form }}
      setForm={setForm}
      tables={tables}
      functions={functions}
      saving={null}
      problem=""
      onSave={vi.fn()}
      onCancel={vi.fn()}
    />,
  );
  return setForm;
}

/** Types into the picker and picks the one option offered by that name. */
async function typeAndPick(testId: string, text: string) {
  const input = screen.getByTestId(testId);
  await userEvent.click(input);
  await userEvent.type(input, text);
  // The list this picker opened, not another picker's.
  const list = await waitFor(() => {
    const id = input.getAttribute("aria-controls");
    const found = id ? document.getElementById(id) : null;
    if (!found) throw new Error(`${testId} opened no list`);
    return found;
  });
  await userEvent.click(within(list).getByRole("option", { name: text, hidden: true }));
}

describe("the add form over more tables than a dropdown shows", () => {
  it.each(["table", "resolver"] as const)(
    "reaches a %s target's source and target tables past the limit by typing",
    async (targetType) => {
      const setForm = renderForm({ targetType });
      await typeAndPick("rel-form-source-table", last);
      expect(setForm).toHaveBeenLastCalledWith(expect.objectContaining({ sourceTableId: last }));
      await typeAndPick("rel-form-target-table", last);
      expect(setForm).toHaveBeenLastCalledWith(expect.objectContaining({ targetTableId: last }));
    },
  );

  it("reaches a resolver past the limit by typing", async () => {
    const setForm = renderForm({ targetType: "resolver" });
    await typeAndPick("rel-form-resolver", "f_149");
    expect(setForm).toHaveBeenLastCalledWith(expect.objectContaining({ resolver: "f_149" }));
  });

  it("reaches a command past the limit by typing", async () => {
    const setForm = renderForm({ targetType: "function" });
    await typeAndPick("rel-form-function", "f_149");
    expect(setForm).toHaveBeenLastCalledWith(
      expect.objectContaining({ targetFunctionName: "f_149" }),
    );
  });
});
