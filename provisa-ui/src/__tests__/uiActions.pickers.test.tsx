// Copyright (c) 2026 SimpleIsHard LLC
// Canary: 2216b173-c888-4d94-9aad-fc7399fe33e4
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2115 (#434): Polly can use every picker. read_screen reports each picker by its accessible
// name with the options it offers and what it holds; fill on a picker refuses, naming its options;
// choose picks by visible label, one option or a list on a multi-select, and reports what the
// picker then holds. The entity form's identifier rules picker is a combobox opening a listbox of
// options.

import { useState } from "react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { fireEvent } from "@testing-library/react";
import { render, screen, waitFor } from "../test-utils/render";
import { Select } from "../components/Select";
import { SummaryMultiSelect } from "../components/graph3d/SummaryMultiSelect";
import { FormLayout } from "../components/form/FormLayout";
import { IdentifierRulesFields } from "../components/entities/IdentifierRulesFields";
import { useKindRulesRequired } from "../components/entities/identifierRules";
import { readScreen, type Screen } from "../mcp/screenState";
import { parseUiActions, runUiActions } from "../mcp/uiActions";
import { resetDataAddresses } from "../lib/dataAddress";

// A choice outside a form asks first (REQ-2471 review 3); the person says yes.
const pace = () => ({ confirm: vi.fn(async () => true), paceMs: 0, waitMs: 1000 });

function EntityRules() {
  const [rules, setRules] = useState<Record<string, string[]>>({});
  const required = useKindRulesRequired(["tax_id"], rules);
  return (
    <FormLayout>
      <IdentifierRulesFields
        kinds={["tax_id"]}
        rules={rules}
        onChange={(kind, picked) => setRules((r) => ({ ...r, [kind]: picked }))}
        required={required}
        testPrefix="entity"
      />
      <span data-testid="held">{(rules.tax_id ?? []).join(",")}</span>
    </FormLayout>
  );
}

function SourceType() {
  const [type, setType] = useState<string | null>(null);
  return (
    <>
      <Select
        label="Type"
        data={[
          { value: "postgresql", label: "PostgreSQL" },
          { value: "mysql", label: "MySQL" },
          { value: "oracle", label: "Oracle", disabled: true },
        ]}
        value={type}
        onChange={setType}
        data-testid="source-type"
      />
      <span data-testid="type">{type ?? ""}</span>
    </>
  );
}

const RULE_LABELS = [
  "Trim spaces",
  "Collapse spaces",
  "Strip punctuation",
  "Digits only",
  "Phone number (E.164)",
  "Lowercase",
  "Uppercase",
  "Normalize names (case, punctuation, legal suffixes)",
];

async function read(): Promise<Screen> {
  const out = await readScreen(100);
  if (typeof out === "string") throw new Error(out);
  return out;
}

beforeEach(() => {
  resetDataAddresses();
  HTMLElement.prototype.checkVisibility = () => true;
  // The pickers are drawn without their page, so the route is one whose page publishes no inputs:
  // on a route of INPUT_ROUTES read_screen waits for the page itself.
  window.history.pushState({}, "", "/");
});

describe("Polly and pickers", () => {
  it("the rules picker is a combobox that opens a listbox of options", async () => {
    render(<EntityRules />);
    const box = screen.getByRole("combobox", { name: "tax_id rules" });
    fireEvent.click(box);
    const list = await screen.findByRole("listbox");
    expect(box).toHaveAttribute("aria-controls", list.id);
    expect([...list.querySelectorAll("[role='option']")].map((o) => o.textContent)).toEqual(
      RULE_LABELS,
    );
  });

  it("read_screen reports a multi-select picker's options and selection, never as a field", async () => {
    render(<EntityRules />);
    const s = await read();
    expect(s.pickers).toEqual([
      {
        label: "tax_id rules",
        multiple: true,
        options: RULE_LABELS,
        moreOptions: 0,
        disabled: [],
        selected: [],
      },
    ]);
    expect(s.fields.map((f) => f.label)).not.toContain("tax_id rules");
  });

  it("read_screen reports a single select's options, the ones it cannot choose, and its selection", async () => {
    render(<SourceType />);
    await runUiActions(
      [{ do: "choose", target: { testId: "source-type" }, option: "MySQL" }],
      pace(),
    );
    const s = await read();
    expect(s.pickers).toEqual([
      {
        label: "Type",
        multiple: false,
        options: ["PostgreSQL", "MySQL", "Oracle"],
        moreOptions: 0,
        disabled: ["Oracle"],
        selected: ["MySQL"],
      },
    ]);
  });

  it("fill on a picker refuses and names the options it offers", async () => {
    render(<EntityRules />);
    const out = await runUiActions(
      [
        {
          do: "fill",
          target: { role: "combobox", name: "tax_id rules" },
          value: "trim, digits_only",
        },
      ],
      pace(),
    );
    expect(out.success).toBe(false);
    expect(out.steps).toEqual([
      'Could not fill the combobox named "tax_id rules": it is a picker, not a text field: ' +
        `choose one or more of the options it offers, ${RULE_LABELS.map((l) => `"${l}"`).join(", ")}.`,
    ]);
    expect(screen.getByTestId("held")).toHaveTextContent("");
  });

  it("choose takes a list on a multi-select, by visible label, and reports what it then holds", async () => {
    render(<EntityRules />);
    const out = await runUiActions(
      [
        {
          do: "choose",
          target: { role: "combobox", name: "tax_id rules" },
          option: ["Trim spaces", "Digits only"],
        },
      ],
      pace(),
    );
    expect(out).toEqual({
      success: true,
      steps: [
        'Chose "Trim spaces", "Digits only" in the combobox named "tax_id rules"; ' +
          'it now holds "Trim spaces", "Digits only".',
      ],
    });
    expect(screen.getByTestId("held")).toHaveTextContent("trim,digits_only");
    expect((await read()).pickers[0].selected).toEqual(["Trim spaces", "Digits only"]);
  });

  it("choose on a multi-select keeps what it holds and adds the option named", async () => {
    render(<EntityRules />);
    const target = { testId: "entity-kind-rules-tax_id" };
    await runUiActions([{ do: "choose", target, option: "Trim spaces" }], pace());
    const out = await runUiActions(
      [{ do: "choose", target, option: ["Trim spaces", "Digits only"] }],
      pace(),
    );
    expect(out.steps).toEqual([
      'Chose "Trim spaces", "Digits only" in the element with test id ' +
        '"entity-kind-rules-tax_id"; it now holds "Trim spaces", "Digits only".',
    ]);
    await waitFor(() => expect(screen.getByTestId("held")).toHaveTextContent("trim,digits_only"));
  });

  it("choose answers an option the picker does not offer at once, naming those it does", async () => {
    render(<EntityRules />);
    const out = await runUiActions(
      [{ do: "choose", target: { role: "combobox", name: "tax_id rules" }, option: "trim" }],
      pace(),
    );
    expect(out.success).toBe(false);
    expect(out.steps[0]).toBe(
      'Could not choose in the combobox named "tax_id rules": it offers no option "trim"; ' +
        `it offers ${RULE_LABELS.map((l) => `"${l}"`).join(", ")}.`,
    );
  });

  it("choose on a single select reports what it holds, and refuses a list or a disabled option", async () => {
    render(<SourceType />);
    const target = { testId: "source-type" };
    expect(await runUiActions([{ do: "choose", target, option: "PostgreSQL" }], pace())).toEqual({
      success: true,
      steps: [
        'Chose "PostgreSQL" in the element with test id "source-type"; it now holds "PostgreSQL".',
      ],
    });
    expect(screen.getByTestId("type")).toHaveTextContent("postgresql");
    const list = await runUiActions(
      [{ do: "choose", target, option: ["PostgreSQL", "MySQL"] }],
      pace(),
    );
    expect(list.steps[0]).toBe(
      'Could not choose in the element with test id "source-type": it holds one option; ' +
        'choose one of "PostgreSQL", "MySQL".',
    );
    const off = await runUiActions([{ do: "choose", target, option: "Oracle" }], pace());
    expect(off.steps[0]).toBe(
      'Could not choose in the element with test id "source-type": its option "Oracle" cannot ' +
        "be chosen.",
    );
  });

  it("choose's option is one label or a non-empty list of labels", () => {
    const target = { testId: "x" };
    expect(
      parseUiActions([{ do: "choose", target, option: ["Trim spaces", "Digits only"] }]),
    ).toEqual([{ do: "choose", target, option: ["Trim spaces", "Digits only"] }]);
    for (const option of [[], ["Trim spaces", 1]]) {
      expect(parseUiActions([{ do: "choose", target, option }])).toBe(
        'actions[0]: "do" must be fill (with value), choose (with option, or a list of options), ' +
          "press or show",
      );
    }
  });

  it("a picker drawn as a button is reported, and chosen in by a list without closing its list", async () => {
    function Layers() {
      const [value, setValue] = useState<string[]>([]);
      return (
        <>
          <SummaryMultiSelect
            label="Layers"
            data={[
              { value: "domains", label: "Domains" },
              { value: "columns", label: "Columns" },
              { value: "tables", label: "Tables", disabled: true },
            ]}
            value={value}
            onChange={setValue}
            testId="layers"
            allText="All layers"
            someText={(n, total) => `${n} of ${total} layers`}
          />
          <span data-testid="layers-held">{value.join(",")}</span>
        </>
      );
    }
    render(<Layers />);
    const out = await runUiActions(
      [{ do: "choose", target: { testId: "layers" }, option: ["Domains", "Columns"] }],
      pace(),
    );
    expect(out.steps).toEqual([
      'Chose "Domains", "Columns" in the element with test id "layers"; ' +
        'it now holds "Domains", "Columns".',
    ]);
    expect(screen.getByTestId("layers-held")).toHaveTextContent("domains,columns");
    expect((await read()).pickers).toEqual([
      {
        label: "Layers",
        multiple: true,
        options: ["Domains", "Columns", "Tables"],
        moreOptions: 0,
        disabled: ["Tables"],
        selected: ["Domains", "Columns"],
      },
    ]);
  });

  it("a native multiple select is a picker: reported, and chosen in by a list", async () => {
    render(
      <label>
        Regions
        <select multiple data-testid="regions" defaultValue={[]}>
          <option value="us">United States</option>
          <option value="eu">Europe</option>
        </select>
      </label>,
    );
    const out = await runUiActions(
      [{ do: "choose", target: { testId: "regions" }, option: ["United States", "Europe"] }],
      pace(),
    );
    expect(out.steps).toEqual([
      'Chose "United States", "Europe" in the element with test id "regions"; ' +
        'it now holds "United States", "Europe".',
    ]);
    expect((await read()).pickers).toEqual([
      {
        label: "Regions",
        multiple: true,
        options: ["United States", "Europe"],
        moreOptions: 0,
        disabled: [],
        selected: ["United States", "Europe"],
      },
    ]);
  });
});
