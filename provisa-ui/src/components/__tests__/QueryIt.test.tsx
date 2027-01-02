// Copyright (c) 2026 Kenneth Stott
// Canary: 6f0c3a8e-1d57-4b92-9e4a-c2b7d815f3a0
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2277 (amended 2026-12-19, QUERY IT OVERFLOW): an object's Query it links never wrap. The
// links that fit stay on the row; the rest move from the end, in order, into a (...) menu at the
// row's end, where each is named by its surface. jsdom draws nothing, so the row's widths are
// stubbed: the heading is 60px wide, each link 80px, the (...) 40px.

import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { act, fireEvent, screen, within } from "@testing-library/react";
import { renderWithProviders } from "../../test-utils/render";
import { QueryIt } from "../QueryIt";
import type { QuerySurface } from "../relationships/relationshipQueries";

// REQ-2469: a person whose rights open every page the links lead to.
vi.mock("../../context/AuthContext", () => ({
  useAuth: () => ({ capabilities: ["chat", "query_development"] }),
}));

const row = { width: 0 };
const observers: ResizeObserverCallback[] = [];

class ResizeObserverMock {
  private readonly callback: ResizeObserverCallback;
  constructor(callback: ResizeObserverCallback) {
    this.callback = callback;
    observers.push(callback);
  }
  observe() {}
  unobserve() {}
  disconnect() {
    observers.splice(observers.indexOf(this.callback), 1);
  }
}

/** The width the row's content takes. */
function contentWidth(el: HTMLElement): number {
  return [...el.children].reduce((sum, c) => {
    const id = (c as HTMLElement).dataset.testid ?? "";
    if (id.endsWith("-query-more")) return sum + 40;
    if (id.startsWith("t-query-")) return sum + 80;
    return sum + 60;
  }, 0);
}

beforeEach(() => {
  observers.length = 0;
  vi.stubGlobal("ResizeObserver", ResizeObserverMock);
  vi.spyOn(HTMLElement.prototype, "clientWidth", "get").mockImplementation(function (
    this: HTMLElement,
  ) {
    return this.classList.contains("query-it-row") ? row.width : 0;
  });
  vi.spyOn(HTMLElement.prototype, "scrollWidth", "get").mockImplementation(function (
    this: HTMLElement,
  ) {
    return this.classList.contains("query-it-row") ? Math.max(row.width, contentWidth(this)) : 0;
  });
});

afterEach(() => {
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
});

function resized(width: number) {
  row.width = width;
  act(() => {
    for (const callback of [...observers]) callback([], {} as ResizeObserver);
  });
}

const SURFACES: QuerySurface[] = ["sql", "graphql", "cypher", "sparql", "rest"];
const onChoose = vi.fn();

function renderRow(width: number, { named = true } = {}) {
  row.width = width;
  renderWithProviders(
    <QueryIt
      surfaces={SURFACES}
      onChoose={onChoose}
      labelOf={(s) => `Read t in ${s}`}
      heading={named ? "Query it" : undefined}
      testIdPrefix="t"
    />,
  );
}

/** The links standing in the row, in order. */
function inRow(): string[] {
  return [...screen.getByTestId("t-query-links").children]
    .map((c) => (c as HTMLElement).dataset.testid ?? "")
    .filter((id) => id.startsWith("t-query-") && id !== "t-query-more");
}

/** The links moved into the (...) menu, in order. */
function inMenu(): string[] {
  const menu = screen.queryByTestId("t-query-menu");
  if (menu === null) return [];
  return within(menu)
    .queryAllByRole("button", { hidden: true })
    .map((b) => b.dataset.testid ?? "");
}

describe("QueryIt", () => {
  it("stands every link on one row when it is wide enough", () => {
    renderRow(1000);
    expect(inRow()).toEqual(SURFACES.map((s) => `t-query-${s}`));
    expect(screen.queryByTestId("t-query-more")).toBeNull();
    expect(screen.getByTestId("t-query-links")).toHaveStyle({ flexWrap: "nowrap" });
  });

  it("moves the links from the end, in order, into a (...) menu when it is narrow", () => {
    renderRow(260);
    // The heading (60px), 2 links (160px) and the (...) (40px) fit 260px; a third would not.
    expect(inRow()).toEqual(["t-query-sql", "t-query-graphql"]);
    expect(inMenu()).toEqual(["t-query-cypher", "t-query-sparql", "t-query-rest"]);
    expect(screen.getByTestId("t-query-more")).toHaveAccessibleName("More actions");
    expect(screen.getByTestId("t-query-links")).toHaveTextContent("Query it");
  });

  it("takes the links back as the row widens, and out as it narrows", () => {
    renderRow(260);
    resized(1000);
    expect(inRow()).toHaveLength(5);
    expect(screen.queryByTestId("t-query-more")).toBeNull();
    resized(340);
    expect(inRow()).toEqual(["t-query-sql", "t-query-graphql", "t-query-cypher"]);
    expect(inMenu()).toEqual(["t-query-sparql", "t-query-rest"]);
  });

  it("names each link in the menu by its surface and opens it from there", () => {
    onChoose.mockClear();
    renderRow(260);
    fireEvent.click(screen.getByTestId("t-query-more"));
    const menu = screen.getByTestId("t-query-menu");
    expect(within(menu).getByTestId("t-query-sparql")).toHaveTextContent("SPARQL");
    fireEvent.click(within(menu).getByTestId("t-query-sparql"));
    expect(onChoose).toHaveBeenCalledWith("sparql");
    expect(screen.getByTestId("t-query-menu")).not.toBeVisible();
  });

  it("overflows an icon row without a heading the same way, named in the menu", () => {
    renderRow(200, { named: false });
    // Without a heading every child is a link or the (...): 2 links (160px) and the (...) fit.
    expect(inRow()).toEqual(["t-query-sql", "t-query-graphql"]);
    fireEvent.click(screen.getByTestId("t-query-more"));
    expect(
      within(screen.getByTestId("t-query-menu")).getByTestId("t-query-rest"),
    ).toHaveTextContent("REST");
  });

  it("names each link by the words its place gives it, in the row and in the menu", () => {
    row.width = 200;
    renderWithProviders(
      <QueryIt
        surfaces={SURFACES}
        onChoose={onChoose}
        labelOf={(s) => `Read t in ${s}`}
        textOf={(s) => `See it in ${s}`}
        testIdPrefix="t"
      />,
    );
    expect(inRow()).toEqual(["t-query-sql", "t-query-graphql"]);
    expect(screen.getByTestId("t-query-sql")).toHaveTextContent("See it in sql");
    fireEvent.click(screen.getByTestId("t-query-more"));
    expect(
      within(screen.getByTestId("t-query-menu")).getByTestId("t-query-rest"),
    ).toHaveTextContent("See it in rest");
  });
});
