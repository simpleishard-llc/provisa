// Copyright (c) 2026 Kenneth Stott
// Canary: 9f4b7c16-52de-4a08-b3c9-60d1e8a7f235
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-205, REQ-2001: a command declared with no columns answers nothing, so choosing a stored
// procedure on the Commands page fills its columns from the OUT and INOUT values its source lists,
// and a form that would save none of them says the command will answer nothing.

import { beforeEach, describe, it, expect, vi } from "vitest";
vi.mock("../../hooks/useDefaultReadRoles", () => ({
  useDefaultReadRoles: () => ["viewer"],
  forgetDefaultReadRoles: () => undefined,
}));
import { fireEvent, render, screen, waitFor, within } from "../../test-utils/render";
import type { Source } from "../../types/admin";

const SALES = {
  id: "sales",
  type: "postgresql",
  host: "",
  port: 0,
  database: "",
  path: "",
  description: "",
  allowedDomains: [],
} as unknown as Source;

const DOMAINS = vi.hoisted(() => ({
  domains: [{ id: "billing", description: "" }],
  loading: false,
  refetch: () => undefined,
}));
const SOURCES = vi.hoisted(() => ({
  sources: [] as unknown[],
  loading: false,
  refetch: async () => ({ data: { sources: [] } }),
}));
const HELD = vi.hoisted(() => ({ functions: [] as unknown[] }));
// One function across renders, as the hook's useCallback keeps it. Apollo adds __typename.
const ROUTINES = vi.hoisted(() => [
  {
    name: "close_order",
    comment: "mutation",
    outputs: [
      { __typename: "RoutineOutputType", name: "total", type: "numeric" },
      { __typename: "RoutineOutputType", name: "note", type: "text" },
    ],
  },
  {
    name: "close_order_day",
    comment: "mutation",
    outputs: [{ __typename: "RoutineOutputType", name: "closed", type: "integer" }],
  },
  { name: "purge", comment: "mutation", outputs: [] },
  { name: "twice", comment: "mutation", outputs: [{ name: "a", type: "text" }] },
  { name: "twice", comment: "mutation", outputs: [{ name: "b", type: "text" }] },
  // A cursor's columns are in no catalog.
  { name: "open_orders", comment: "mutation", outputs: [], givesValues: true },
]);
const OFFER = vi.hoisted(
  () => async () =>
    ROUTINES.map((r) => ({ givesValues: r.outputs.length > 0, sourceRead: false, ...r })),
);

vi.mock("../../api/actions", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../../api/actions")>()),
  fetchActions: vi.fn(async () => ({ functions: HELD.functions, webhooks: [] })),
  saveFunction: vi.fn().mockResolvedValue(undefined),
}));

vi.mock("../../api/admin", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../../api/admin")>()),
  fetchOrgRoles: vi.fn().mockResolvedValue([{ id: "admin" }]),
}));

vi.mock("../../context/AuthContext", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../../context/AuthContext")>()),
  useAuth: () => ({
    role: "admin",
    selectedRoles: ["admin"],
    actingRoles: "admin",
    capabilities: ["admin", "table_registration"],
    domainAccess: ["*"],
    activeOrgId: "acme",
  }),
}));

vi.mock("../../hooks/useAdminQueries", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../../hooks/useAdminQueries")>()),
  useSources: () => SOURCES,
  useDomains: () => DOMAINS,
  useAvailableFunctionsLazy: () => OFFER,
}));

import { saveFunction } from "../../api/actions";
import { CommandsPage } from "../CommandsPage";

const panel = () => screen.getByTestId("commands-split-panel");
const typeName = (name: string) =>
  fireEvent.change(screen.getByTestId("command-function-input"), { target: { value: name } });
const columns = () =>
  screen.queryAllByTestId(/^output-column-\d+$/).map((row) =>
    within(row)
      .getAllByRole("textbox")
      .map((box) => (box as HTMLInputElement).value)
      .join(": "),
  );
const removeColumn = (name: string) =>
  fireEvent.click(screen.getByRole("button", { name: `remove output column ${name}` }));
const warning = () => screen.queryByTestId("command-answers-nothing");

async function choose(testId: string, option: RegExp) {
  fireEvent.click(screen.getByTestId(testId));
  fireEvent.click(await screen.findByRole("option", { name: option, hidden: true }));
}

async function startCommand() {
  render(<CommandsPage />);
  fireEvent.click(await screen.findByTestId("commands-toggle-form"));
  await choose("command-source-select", /^sales \(postgresql\)/);
  await screen.findByText(/routines in this schema are on offer/);
}

async function save() {
  fireEvent.change(within(panel()).getByLabelText(/^Name/), { target: { value: "close_it" } });
  await choose("command-domain-select", /^billing/);
  fireEvent.submit(document.getElementById("commands-form") as HTMLFormElement);
  await waitFor(() => expect(saveFunction).toHaveBeenCalled());
  return vi.mocked(saveFunction).mock.calls[0][0];
}

const command = (over: Record<string, unknown>) => ({
  name: "close_it",
  sourceId: "sales",
  schemaName: "public",
  functionName: "close_order",
  returns: "",
  arguments: [],
  visibleTo: ["admin"],
  domainId: "billing",
  description: "",
  kind: "mutation",
  implKind: "source_procedure",
  binding: {},
  outputColumns: [],
  ...over,
});

async function editCommand(over: Record<string, unknown>) {
  HELD.functions = [command(over)];
  render(<CommandsPage />);
  fireEvent.click(await screen.findByTestId("commands-fn-row-close_it"));
  fireEvent.click(await screen.findByRole("button", { name: "Edit close_it" }));
  await screen.findByText(/routines in this schema are on offer/);
}

beforeEach(() => {
  SOURCES.sources = [SALES];
  HELD.functions = [];
  vi.mocked(saveFunction).mockClear();
  localStorage.clear();
  vi.stubGlobal(
    "fetch",
    vi.fn(async () => new Response("{}", { status: 404 })),
  );
});

describe("+ Command, a source's stored procedure", () => {
  it("fills in the values the procedure gives back, and saves them", async () => {
    await startCommand();
    typeName("close_order");
    expect(columns()).toEqual(["total: numeric", "note: text"]);
    expect(warning()).toBeNull();

    const saved = await save();
    expect(saved.outputColumns).toEqual([
      { name: "total", type: "numeric" },
      { name: "note", type: "text" },
    ]);
    expect(saved.returnSchema).not.toBeNull();
  });

  it("says the command will answer nothing once every column is removed", async () => {
    await startCommand();
    typeName("close_order");
    removeColumn("total");
    expect(warning()).toBeNull();
    removeColumn("note");
    expect(warning()).toHaveTextContent(
      "close_order gives back values, but this command has no output columns. Saved this way, it will answer nothing.",
    );
    expect((await save()).outputColumns).toEqual([]);
  });

  it("keeps nothing of a procedure whose name is only the start of another's", async () => {
    await startCommand();
    typeName("close_order");
    typeName("close_order_");
    expect(columns()).toEqual([]);
    typeName("close_order_day");
    expect(columns()).toEqual(["closed: integer"]);
  });

  it("says nothing of a procedure that gives back no value", async () => {
    await startCommand();
    typeName("close_order");
    typeName("purge");
    expect(columns()).toEqual([]);
    expect(warning()).toBeNull();
    expect((await save()).outputColumns).toEqual([]);
  });

  it("fills in neither of two routines of one name, and says it will answer nothing", async () => {
    await startCommand();
    typeName("twice");
    expect(columns()).toEqual([]);
    expect(warning()).toBeInTheDocument();
  });
});

describe("+ Command, columns left from another routine", () => {
  it("leave with the schema they were listed in", async () => {
    await startCommand();
    typeName("close_order");
    fireEvent.change(screen.getByTestId("command-schema-input"), { target: { value: "other" } });
    expect(columns()).toEqual([]);
    typeName("purge");
    expect((await save()).outputColumns).toEqual([]);
  });

  it("are shown while they would be saved", async () => {
    await startCommand();
    typeName("close_order");
    fireEvent.change(screen.getByDisplayValue("total"), { target: { value: "amount" } });
    typeName("purge");
    expect(columns()).toEqual(["amount: numeric", "note: text"]);
  });

  it("a cursor's columns are typed by hand, and none says it will answer nothing", async () => {
    await startCommand();
    typeName("open_orders");
    expect(columns()).toEqual([]);
    expect(warning()).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "+ Add Output Column" }));
    fireEvent.change(screen.getByPlaceholderText("column"), { target: { value: "id" } });
    expect(warning()).toBeNull();
    const saved = await save();
    expect(saved.outputColumns).toEqual([{ name: "id", type: "text" }]);
    expect(saved.returnSchema).not.toBeNull();
  });
});

describe("a saved command of a stored procedure", () => {
  it("is left as it was saved, and says it answers nothing", async () => {
    await editCommand({ outputColumns: [] });
    expect(columns()).toEqual([]);
    await waitFor(() => expect(warning()).toBeInTheDocument());
  });

  it("shows its columns to edit", async () => {
    await editCommand({ outputColumns: [{ name: "total", type: "numeric" }] });
    expect(columns()).toEqual(["total: numeric"]);
    expect(warning()).toBeNull();
  });

  it("keeps a masked column's mask while its procedure's name is typed again", async () => {
    const masks = [{ roles: ["admin"], mask: "***" }];
    await editCommand({
      outputColumns: [
        { name: "total", type: "numeric" },
        { name: "note", type: "text", masks },
      ],
    });
    typeName("close_orde");
    typeName("close_order");
    fireEvent.submit(document.getElementById("commands-form") as HTMLFormElement);
    await waitFor(() => expect(saveFunction).toHaveBeenCalled());
    expect(vi.mocked(saveFunction).mock.calls[0][0].outputColumns).toEqual([
      { name: "total", type: "numeric" },
      { name: "note", type: "text", masks },
    ]);
  });

  it("keeps the registered table it returns while its procedure's name is typed again", async () => {
    await editCommand({ returns: "public.orders", outputColumns: null });
    typeName("close_orde");
    typeName("close_order");
    expect(warning()).toBeNull();
    fireEvent.submit(document.getElementById("commands-form") as HTMLFormElement);
    await waitFor(() => expect(saveFunction).toHaveBeenCalled());
    expect(vi.mocked(saveFunction).mock.calls[0][0]).toMatchObject({
      returns: "public.orders",
      outputColumns: null,
    });
  });

  it("drops the filled-in columns when it returns a registered table instead", async () => {
    await editCommand({
      outputColumns: [
        { name: "total", type: "numeric" },
        { name: "note", type: "text" },
      ],
    });
    await choose("command-return-type-select", /^Registered table/);
    expect(warning()).toBeInTheDocument();
    await choose("command-return-type-select", /^Own columns/);
    expect(columns()).toEqual(["total: numeric", "note: text"]);
    expect(warning()).toBeNull();
  });
});
