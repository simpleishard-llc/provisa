// Copyright (c) 2026 Kenneth Stott
// Canary: 12d1bc68-8088-427a-882b-3ce89306b54a
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-860: a table's own freshness guarantee, which overrides its source's.

import { describe, expect, it, vi } from "vitest";
import { fireEvent, render, screen, within } from "../../../test-utils/render";
import { FormLayout } from "../../../components/form/FormLayout";
import type { Source } from "../../../types/admin";
import { offersFreshnessGuarantee } from "../freshnessGuarantee";
import { FreshnessGuaranteeField } from "../FreshnessGuaranteeField";

const source = (freshnessGate: boolean, changeSignal = "ttl") =>
  ({ freshnessGate, changeSignal }) as Source;

function renderField(value: boolean | null, from: Source) {
  const onChange = vi.fn();
  render(
    <FormLayout>
      <FreshnessGuaranteeField value={value} source={from} onChange={onChange} />
    </FormLayout>,
  );
  return onChange;
}

const choose = (text: string) => {
  const select = screen.getByTestId("table-freshness-guarantee-select");
  fireEvent.click(select);
  const listbox = document.getElementById(select.getAttribute("aria-controls") as string);
  fireEvent.click(within(listbox as HTMLElement).getByText(text));
};

describe("FreshnessGuaranteeField", () => {
  it.each([
    [true, "As its source: guaranteed"],
    [false, "As its source: not guaranteed"],
  ])("says what the source gives a table that sets nothing (%s)", (gate, text) => {
    renderField(null, source(gate));
    expect(screen.getByTestId("table-freshness-guarantee-select")).toHaveValue(text);
  });

  it("stores the table's own choice either way, and nothing to follow the source", () => {
    const onChange = renderField(null, source(true));
    choose("Not guaranteed");
    expect(onChange).toHaveBeenLastCalledWith(false);
    choose("Guaranteed");
    expect(onChange).toHaveBeenLastCalledWith(true);
  });

  it("goes back to the source's by storing nothing", () => {
    const onChange = renderField(false, source(true));
    choose("As its source: guaranteed");
    expect(onChange).toHaveBeenLastCalledWith(null);
  });

  it("is offered where a read can check freshness, or where the table states a value", () => {
    const table = (changeSignal: string | null, freshnessGate: boolean | null = null) => ({
      changeSignal,
      freshnessGate,
    });
    expect(offersFreshnessGuarantee(table(null), source(false))).toBe(true);
    expect(offersFreshnessGuarantee(table("kafka"), source(false))).toBe(false);
    expect(offersFreshnessGuarantee(table(null), source(false, "native"))).toBe(false);
    expect(offersFreshnessGuarantee(table("kafka", true), source(false))).toBe(true);
  });
});
