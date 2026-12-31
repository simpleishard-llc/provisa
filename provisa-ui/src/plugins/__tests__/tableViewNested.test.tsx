// Copyright (c) 2026 Kenneth Stott
// Canary: 50d2a02f-d067-4d8b-8813-05968489c24c
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2427: the GraphQL results table draws a nested record as columns and a list as a subtable
// under its row, which stays with its row when the table is sorted.

import { afterEach, beforeEach, expect, it, vi } from "vitest";
import userEvent from "@testing-library/user-event";
import { render, screen, within } from "../../test-utils/render";

const response = {
  data: {
    pets: [
      { name: "Rex", breed: { name: "Lab" }, inquiries: [{ id: 1 }, { id: 2 }] },
      { name: "Ace", breed: { name: "Pug" }, inquiries: [{ id: 3 }] },
      { name: "Tom", breed: null, inquiries: [] },
    ],
  },
};
const editors = vi.hoisted(() => ({
  responseEditor: { getValue: (): string => "" },
  queryEditor: { getValue: () => "{ pets { name } }" },
  variableEditor: { getValue: () => "" },
}));
vi.mock("@graphiql/react", () => ({ useEditorContext: () => editors }));
vi.mock("../../context/AuthContext", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../../context/AuthContext")>()),
  useAuth: () => ({ actingRoles: "analyst" }),
}));
vi.mock("../graphqlResponseStore", () => ({
  keepResponse: vi.fn(async () => undefined),
  restoreResponse: vi.fn(async () => null),
}));

import { ResponseTableOverlay } from "../table-view";

let panel: HTMLElement;
beforeEach(() => {
  editors.responseEditor.getValue = () => JSON.stringify(response);
  panel = document.createElement("div");
  panel.className = "graphiql-response";
  document.body.append(panel);
});
afterEach(() => panel.remove());

const names = () =>
  screen.getAllByRole("cell", { name: /^(Rex|Ace|Tom)$/ }).map((c) => c.textContent);

it("opens a row's list under it, and keeps it with its row when sorted", async () => {
  render(<ResponseTableOverlay />);
  await userEvent.click(await screen.findByRole("button", { name: "Table" }));
  expect(screen.getByRole("columnheader", { name: "breed.name" })).toBeInTheDocument();
  expect(screen.getAllByText(/^\d rows?$/).map((c) => c.textContent)).toEqual([
    "2 rows",
    "1 row",
    "0 rows",
  ]);
  const rex = screen.getByRole("cell", { name: "Rex" }).closest("tr")!;
  await userEvent.click(within(rex).getByRole("button", { name: "Expand" }));
  await userEvent.click(screen.getByRole("columnheader", { name: "name" }));
  expect(names()).toEqual(["Ace", "Rex", "Tom"]);
  const under = screen.getByTestId("nested-inquiries").closest("tr")!;
  expect(under.previousElementSibling).toBe(
    screen.getByRole("cell", { name: "Rex" }).closest("tr"),
  );
  // A list sorts by its number of items.
  await userEvent.click(screen.getByRole("columnheader", { name: "inquiries" }));
  expect(names()).toEqual(["Tom", "Ace", "Rex"]);
});

it("copies and downloads one CSV row per list item, the parent's values on each", async () => {
  const user = userEvent.setup();
  const wrote = vi.spyOn(navigator.clipboard, "writeText").mockResolvedValue();
  const csv = "name,breed.name,inquiries.id\nRex,Lab,1\nRex,Lab,2\nAce,Pug,3\nTom,,";
  const made: Blob[] = [];
  vi.stubGlobal(
    "URL",
    Object.assign(URL, {
      createObjectURL: (b: Blob) => (made.push(b), "blob:x"),
      revokeObjectURL: () => {},
    }),
  );
  render(<ResponseTableOverlay />);
  await user.click(await screen.findByRole("button", { name: "Table" }));
  const buttons = within(document.querySelector<HTMLElement>(".response-view-toggle")!);
  const [download, copy] = buttons.getAllByRole("button").slice(-2);
  expect(download).toHaveTextContent("CSV");
  await user.click(copy);
  expect(wrote).toHaveBeenCalledWith(csv);
  await user.click(download);
  expect(await made[0].text()).toBe(csv);
});
