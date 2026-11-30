// Copyright (c) 2026 Kenneth Stott
// Canary: 0b7e3c58-4d1f-4a96-8e27-f3a6c9d1b542
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2277 rule 4: a significant dialog's deep link survives a reload and opens in a new tab with
// the same state. The dialog is open while the URL holds its parameter (useDialogParam): opening
// and closing are history entries, moving within it replaces the entry, and a page rendered at the
// address opens it.

import { describe, expect, it } from "vitest";
import { useLocation, useNavigationType } from "react-router-dom";
import { useState } from "react";
import { fireEvent, render, screen } from "../../../test-utils/render";
import { OPEN, useDialogParam } from "../useDialogParam";
import { useProfileReviewParam } from "../../../pages/tables/useProfileReviewParam";
import { ClaimsCallout } from "../../../pages/data-products/dataProductDq";
import type { ProductDqEntry } from "../../../api/lineage";

/** The address and how the router last moved to it. */
function Where() {
  const { search } = useLocation();
  return (
    <>
      <span data-testid="search">{search}</span>
      <span data-testid="nav">{useNavigationType()}</span>
    </>
  );
}

const search = () => screen.getByTestId("search").textContent;
const nav = () => screen.getByTestId("nav").textContent;

const click = (testId: string) => fireEvent.click(screen.getByTestId(testId));
const value = () => screen.getByTestId("value").textContent;

describe("useDialogParam", () => {
  function Probe() {
    const dialog = useDialogParam("thing");
    return (
      <>
        <span data-testid="value">{String(dialog.value)}</span>
        <button data-testid="open" onClick={() => dialog.open()} />
        <button data-testid="open-with" onClick={() => dialog.open("a", { table: "9" })} />
        <button data-testid="replace" onClick={() => dialog.replace("7")} />
        <button data-testid="close" onClick={() => dialog.close()} />
        <button data-testid="close-with" onClick={() => dialog.close(["table"])} />
        <Where />
      </>
    );
  }

  it("reads the dialog's state from the address it is opened at", () => {
    render(<Probe />, { initialEntries: ["/x?thing=42&other=1"] });
    expect(value()).toBe("42");
  });

  it("opens and closes as history entries, and moves within the dialog in place", () => {
    render(<Probe />, { initialEntries: ["/x?other=1"] });
    expect(value()).toBe("null");
    click("open");
    expect(search()).toBe(`?other=1&thing=${OPEN}`);
    expect(nav()).toBe("PUSH");
    click("replace");
    expect(search()).toBe("?other=1&thing=7");
    expect(nav()).toBe("REPLACE");
    click("close");
    expect(search()).toBe("?other=1");
    expect(nav()).toBe("PUSH");
  });

  it("sets and drops the parameters it is read with", () => {
    render(<Probe />, { initialEntries: ["/x"] });
    click("open-with");
    expect(search()).toBe("?table=9&thing=a");
    click("close-with");
    expect(search()).toBe("");
  });
});

describe("a profile run's review (useProfileReviewParam)", () => {
  function Probe({ namesTable }: { namesTable: boolean }) {
    const reviews = useProfileReviewParam(namesTable);
    const [refused, setRefused] = useState("");
    return (
      <>
        <span data-testid="value">{String(reviews.review)}</span>
        <span data-testid="table">{String(reviews.tableId)}</span>
        <span data-testid="refused">{refused}</span>
        <button data-testid="open" onClick={() => reviews.open("classifications", 5)} />
        <button
          data-testid="open-bare"
          onClick={() => {
            try {
              reviews.open("constraints");
            } catch (e) {
              setRefused((e as Error).message);
            }
          }}
        />
        <button data-testid="close" onClick={() => reviews.close()} />
        <Where />
      </>
    );
  }

  it("opens the review the address names", () => {
    render(<Probe namesTable={false} />, {
      initialEntries: ["/tables?table=3&review=constraints"],
    });
    expect(value()).toBe("constraints");
  });

  it("opens none for a value that names no review", () => {
    render(<Probe namesTable={false} />, { initialEntries: ["/tables?table=3&review=other"] });
    expect(value()).toBe("null");
  });

  it("names its table where the page shows several tables' profiles", () => {
    render(<Probe namesTable />, { initialEntries: ["/data-products?product=p"] });
    click("open");
    expect(search()).toBe("?product=p&table=5&review=classifications");
    expect(screen.getByTestId("table").textContent).toBe("5");
    click("close");
    expect(search()).toBe("?product=p");
  });

  it("refuses to open on such a page without its table", () => {
    render(<Probe namesTable />, { initialEntries: ["/data-products?product=p"] });
    click("open-bare");
    expect(screen.getByTestId("refused").textContent).toMatch(/names its table/);
    expect(search()).toBe("?product=p");
  });
});

describe("a product's promises (ClaimsCallout)", () => {
  const check: ProductDqEntry = {
    checker_table_id: 11,
    domain_id: "sales",
    table_name: "orders_checks",
    alias: null,
    description: "Orders are whole",
    owner_product_ids: ["p"],
    checked_table_id: 4,
    checked_table: { id: 4, domain_id: "sales", table_name: "orders", alias: null },
    rules: [],
    latest_outcome: "pass",
    latest_run_at: null,
    failing_checks: [],
  };

  it("opens its list from the deep link", async () => {
    render(<ClaimsCallout kind="promises" checks={[check]} testId="claims" />, {
      initialEntries: ["/data-products?product=p&dq=promises"],
    });
    expect(await screen.findByRole("dialog", { name: /^Promises:/ })).toBeTruthy();
  });

  it("opens no other kind's list from it", () => {
    render(<ClaimsCallout kind="expectations" checks={[check]} testId="claims" />, {
      initialEntries: ["/data-products?product=p&dq=promises"],
    });
    expect(screen.queryByRole("dialog")).toBeNull();
  });

  it("writes the deep link when opened", async () => {
    render(
      <>
        <ClaimsCallout kind="promises" checks={[check]} testId="claims" />
        <Where />
      </>,
      { initialEntries: ["/data-products?product=p"] },
    );
    expect(screen.queryByRole("dialog")).toBeNull();
    fireEvent.click(screen.getByTestId("claims"));
    expect(search()).toBe("?product=p&dq=promises");
    expect(await screen.findByRole("dialog", { name: /^Promises:/ })).toBeTruthy();
  });
});
