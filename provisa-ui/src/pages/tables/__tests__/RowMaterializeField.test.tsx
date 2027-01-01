// Copyright (c) 2026 Kenneth Stott
// Canary: a4d23855-e97e-4670-99a5-a25a13ad7bf8
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-1865: the "Replicate row by row" tick, and the docs section its (?) opens.

import { describe, expect, it, vi } from "vitest";
import userEvent from "@testing-library/user-event";
import { render, screen } from "../../../test-utils/render";
import { FormLayout } from "../../../components/form/FormLayout";
import { RowMaterializeField } from "../RowMaterializeField";

function renderField(onChange = vi.fn()) {
  render(
    <FormLayout>
      <RowMaterializeField checked={false} onChange={onChange} testId="row-materialize" />
    </FormLayout>,
  );
  return onChange;
}

describe("RowMaterializeField", () => {
  it("links its help to the row-level replication section", async () => {
    renderField();
    await userEvent.click(screen.getByRole("img", { name: /^Keep only the rows/ }));
    // Hidden elements included: jsdom lays nothing out, so the open card reads as hidden
    // (FieldHelp.test.tsx).
    const link = await screen.findByRole("link", { name: "Read the documentation", hidden: true });
    expect(link).toHaveAttribute("href", "/docs?page=configuration/#row-level-replication");
  });

  it("reports the tick", async () => {
    const onChange = renderField();
    await userEvent.click(screen.getByTestId("row-materialize"));
    expect(onChange).toHaveBeenCalledWith(true);
  });
});
