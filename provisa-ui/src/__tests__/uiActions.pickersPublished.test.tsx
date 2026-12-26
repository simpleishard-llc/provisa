// Copyright (c) 2026 SimpleIsHard LLC
// Canary: 31defce8-df88-4ca7-a11c-4a9e201cbf4e
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2115 (#434): the pickers built on Mantine's Combobox rather than the standard dropdowns
// publish to mcp/pickers.ts too, so read_screen reports their options and selection and choose
// picks in them: the entitlement picker's levels (each choice named by its identifier, as a short
// name repeats across tables) and the Kaggle dataset search. Every standard MultiSelect is a
// combobox.

import { useState } from "react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { fireEvent } from "@testing-library/react";
import { render, screen } from "../test-utils/render";
import type { KindInfo, NamesNode } from "../api/entitlements";
import { EntitlementPicker } from "../components/entitlements/EntitlementPicker";
import { MultiSelect } from "../components/MultiSelect";
import { FormLayout } from "../components/form/FormLayout";
import { readScreen, type Screen } from "../mcp/screenState";
import { runUiActions } from "../mcp/uiActions";
import { resetDataAddresses } from "../lib/dataAddress";

const search = vi.fn();

vi.mock("../hooks/useAdminQueries", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../hooks/useAdminQueries")>()),
  useCreateSource: () => ({ createSource: vi.fn() }),
  useKaggleDatasetsLazy: () => search,
  useKaggleTokenValidLazy: () => async () => true,
  useStageKaggleDataset: () => ({ stageKaggleDataset: vi.fn() }),
}));

import { KaggleFormSection } from "../pages/sources/KaggleFormSection";

// A choice outside a form asks first (REQ-2471 review 3); the person says yes.
const pace = () => ({ confirm: vi.fn(async () => true), paceMs: 0, waitMs: 1000 });

async function read(): Promise<Screen> {
  const out = await readScreen(100);
  if (typeof out === "string") throw new Error(out);
  return out;
}

const n = (id: string, children: NamesNode[] = []): NamesNode => ({
  id,
  label: id.split(".").pop() ?? id,
  children,
});
// Two tables named "orders", in different domains: their short names alone would not say which.
const NAMES: NamesNode[] = [
  n("finance", [n("finance.orders"), n("finance.revenue")]),
  n("sales", [n("sales.orders")]),
];
const TABLES: KindInfo = { kind: "tables", semantic: true, tree_depth: 2 };

function Entitlements() {
  const [value, setValue] = useState<string[]>([]);
  return (
    <>
      <EntitlementPicker
        label="Entries"
        kind={TABLES}
        names={NAMES}
        value={value}
        onChange={setValue}
        roleIds={[]}
      />
      <output data-testid="value">{value.join(",")}</output>
    </>
  );
}

beforeEach(() => {
  resetDataAddresses();
  HTMLElement.prototype.checkVisibility = () => true;
  search.mockReset();
});

afterEach(() => {
  window.history.pushState({}, "", "/");
});

describe("Polly and the pickers built on Combobox", () => {
  it("every standard MultiSelect is a combobox", () => {
    render(
      <MultiSelect
        label="Roles"
        options={[{ id: "a", label: "A" }]}
        value={[]}
        onChange={vi.fn()}
      />,
    );
    expect(screen.getByRole("combobox", { name: "Roles" })).toBeInTheDocument();
    expect(screen.queryByRole("textbox", { name: "Roles" })).toBeNull();
  });

  it("read_screen reports each level of the entitlement picker by identifier, never as a field", async () => {
    render(<Entitlements />);
    const s = await read();
    expect(s.pickers).toEqual([
      {
        label: "Domains",
        multiple: true,
        options: ["finance", "sales"],
        moreOptions: 0,
        disabled: [],
        selected: [],
      },
      {
        label: "Tables",
        multiple: true,
        options: ["finance.orders", "finance.revenue", "sales.orders"],
        moreOptions: 0,
        disabled: [],
        selected: [],
      },
    ]);
    expect(s.fields.map((f) => f.label)).not.toContain("Tables");
  });

  it("choose picks a table by its identifier and reports what the level then holds", async () => {
    render(<Entitlements />);
    const out = await runUiActions(
      [
        {
          do: "choose",
          target: { testId: "entitlement-picker-tables-search" },
          option: ["sales.orders", "finance.revenue"],
        },
      ],
      pace(),
    );
    expect(out).toEqual({
      success: true,
      steps: [
        'Chose "sales.orders", "finance.revenue" in the element with test id ' +
          '"entitlement-picker-tables-search"; it now holds "sales.orders", "finance.revenue".',
      ],
    });
    expect(screen.getByTestId("value")).toHaveTextContent("sales.orders,finance.revenue");
  });

  it("read_screen reports the Kaggle datasets found and the one chosen; choose picks by title", async () => {
    search.mockResolvedValue([
      { ref: "arshid/iris-flower-dataset", title: "Iris Flower Dataset", subtitle: "150 rows" },
      { ref: "uciml/iris", title: "Iris Species", subtitle: "UCI" },
    ]);
    render(
      <FormLayout>
        <KaggleFormSection onSourceCreated={vi.fn()} />
      </FormLayout>,
    );
    fireEvent.change(screen.getByTestId("kaggle-token-input"), { target: { value: "t" } });
    fireEvent.click(screen.getByTestId("kaggle-validate-token-button"));
    await screen.findByTestId("kaggle-dataset-search-input");
    await vi.waitFor(() => expect(search).toHaveBeenCalled());
    await vi.waitFor(async () =>
      expect((await read()).pickers).toEqual([
        {
          label: "Search Kaggle Datasets",
          multiple: false,
          options: ["Iris Flower Dataset", "Iris Species"],
          moreOptions: 0,
          disabled: [],
          selected: [],
        },
      ]),
    );
    const out = await runUiActions(
      [{ do: "choose", target: { testId: "kaggle-dataset-search-input" }, option: "Iris Species" }],
      pace(),
    );
    expect(out).toEqual({
      success: true,
      steps: [
        'Chose "Iris Species" in the element with test id "kaggle-dataset-search-input"; ' +
          'it now holds "Iris Species".',
      ],
    });
    expect(screen.getByTestId("kaggle-selected-dataset")).toHaveTextContent("uciml/iris");
  });
});
