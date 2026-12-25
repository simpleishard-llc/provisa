// Copyright (c) 2026 Kenneth Stott
// Canary: e7d4ac3f-7121-4c2f-8770-db14e7a4b8ad
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// The Commands page shows a command's detail in a panel at the right of its two lists, one at
// a time. A command's actions are in the panel's head. A command is run through its Query it line,
// as a table is (REQ-1159, amended 2026-11-27): there is no Test button. "+ Command" asks only what
// a command needs in order to exist; saved, it is selected and opens in edit.

import { afterEach, beforeEach, describe, it, expect, vi } from "vitest";
// REQ-2365: the org's default read roles, which a role list equal to shows nothing.
vi.mock("../../hooks/useDefaultReadRoles", () => ({
  useDefaultReadRoles: () => ["viewer"],
  forgetDefaultReadRoles: () => undefined,
}));
import { fireEvent, render, screen, waitFor, within } from "../../test-utils/render";
import userEvent from "@testing-library/user-event";
import { Route, Routes, useLocation } from "react-router-dom";
import type { TrackedFunction, TrackedWebhook } from "../../api/actions";
import { expectFilterFindsEveryCell } from "../../test-utils/listFilter";

const fn = (name: string): TrackedFunction =>
  ({
    name,
    sourceId: "sales-pg",
    schemaName: "public",
    functionName: name,
    returns: "public.orders",
    arguments: [{ name: "order_id", type: "Int" }],
    visibleTo: ["admin"],
    domainId: "sales",
    description: "Refunds one order",
    kind: "mutation",
    implKind: "source_procedure",
    binding: {},
  }) as unknown as TrackedFunction;
const wh = (name: string): TrackedWebhook =>
  ({
    name,
    url: "https://hooks.example.com/ops",
    method: "POST",
    timeoutMs: 5000,
    returns: null,
    inlineReturnType: [],
    arguments: [],
    visibleTo: [],
    domainId: "",
    description: "",
    kind: "mutation",
    approved: true,
  }) as unknown as TrackedWebhook;

const NO_SOURCES = vi.hoisted(() => ({ sources: [], loading: false, refetch: () => undefined }));
const NO_DOMAINS = vi.hoisted(() => ({ domains: [], loading: false, refetch: () => undefined }));
let ACTIONS: { functions: TrackedFunction[]; webhooks: TrackedWebhook[] };
const saveWebhook = vi.fn();

vi.mock("../../api/actions", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../../api/actions")>()),
  fetchActions: vi.fn(async () => ACTIONS),
  saveFunction: vi.fn().mockResolvedValue(undefined),
  saveWebhook: (...args: unknown[]) => saveWebhook(...args),
}));

// A command's output columns' governance: no terms, no classification decisions.
vi.mock("../../api/glossary", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../../api/glossary")>()),
  fetchCommandColumnTerms: vi.fn(async () => ({})),
}));
vi.mock("../../api/profiler", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../../api/profiler")>()),
  fetchCommandClassifications: vi.fn(async () => ({ decisions: [] })),
}));

vi.mock("../../api/admin", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../../api/admin")>()),
  fetchOrgRoles: vi.fn().mockResolvedValue([{ id: "admin" }, { id: "analyst" }]),
}));

vi.mock("../../context/AuthContext", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../../context/AuthContext")>()),
  useAuth: () => ({
    role: "admin",
    selectedRoles: ["admin"],
    capabilities: ["chat", "query_development", "admin", "table_registration"],
    domainAccess: ["*"],
    activeOrgId: "acme",
    actingRoles: "admin",
  }),
}));

vi.mock("../../hooks/useAdminQueries", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../../hooks/useAdminQueries")>()),
  // The same lists every render: the page reacts to a change of them.
  useSources: () => NO_SOURCES,
  useDomains: () => NO_DOMAINS,
  useTables: () => SALES_TABLES,
}));

// What the role is served: refund_order's GraphQL field and its name on each surface.
const SALES_TABLES = vi.hoisted(() => ({
  tables: [
    {
      id: 1,
      sourceId: "sales-pg",
      schemaName: "public",
      domainId: "sales",
      tableName: "orders",
      alias: null,
      columns: [],
    },
  ],
  loading: false,
  refetch: () => undefined,
}));
const GRAPH_SCHEMA = {
  node_labels: [],
  relationship_types: [],
  root_fields: [{ domain_id: "sales", table_name: "orders", graphql_field: "sales__orders" }],
  commands: [
    {
      command: "refund_order",
      domain_id: "sales",
      graphql_root: "Mutation",
      graphql_field: "sales__refundOrder",
      names: {
        sql: "refund_order",
        cypher: "refund_order",
        rest: "refund_order",
        mcp: null,
        grpc: "refund_order",
      },
    },
  ],
};
vi.mock("../../api/metaGraph", async (importOriginal) => {
  const real = await importOriginal<typeof import("../../api/metaGraph")>();
  const schema = new real.RoleSchema({
    __schema: {
      queryType: { name: "Query" },
      types: [
        { name: "Query", fields: [{ name: "sales__orders", type: { kind: "LIST", name: null } }] },
        {
          name: "Mutation",
          fields: [{ name: "sales__refundOrder", type: { kind: "SCALAR", name: "Int" } }],
        },
      ],
    },
  });
  return {
    ...real,
    metaReader: vi.fn(async () => ({
      schema,
      roots: new Map([["sales.orders", "sales__orders"]]),
    })),
  };
});

import { CommandsPage } from "../CommandsPage";
import { objectHref } from "../../components/tagObjectLink";

const panel = () => screen.queryByTestId("commands-split-panel");

beforeEach(() => {
  ACTIONS = { functions: [fn("refund_order"), fn("close_period")], webhooks: [wh("notify_ops")] };
  saveWebhook.mockReset().mockResolvedValue(undefined);
  vi.stubGlobal(
    "fetch",
    vi.fn(async (url: string) =>
      String(url).startsWith("/data/graph-schema")
        ? new Response(JSON.stringify(GRAPH_SCHEMA), { status: 200 })
        : new Response(JSON.stringify({ classes: [], edges: [], prefixes: {} }), { status: 200 }),
    ),
  );
});
afterEach(() => vi.unstubAllGlobals());

describe("the Commands lists' search", () => {
  it("lists the commands matching every word of the search, or either side of or, in both lists", async () => {
    render(<CommandsPage />);
    await screen.findByTestId("commands-fn-row-refund_order");
    fireEvent.change(screen.getByTestId("filter-input"), { target: { value: "refund or notify" } });
    expect(screen.getByTestId("commands-fn-row-refund_order")).toBeInTheDocument();
    expect(screen.getByTestId("commands-wh-row-notify_ops")).toBeInTheDocument();
    expect(screen.queryByTestId("commands-fn-row-close_period")).toBeNull();
  });

  it("finds each command by every text its row shows, in both lists", async () => {
    ACTIONS = {
      functions: [
        fn("refund_order"),
        {
          ...fn("close_period"),
          sourceId: "ledger-db",
          schemaName: "books",
          returns: null,
          returnSchema: { fields: [] },
          arguments: [],
          visibleTo: [],
          domainId: "finance",
        } as unknown as TrackedFunction,
      ],
      webhooks: [
        wh("notify_ops"),
        {
          ...wh("page_oncall"),
          url: "https://pager.example.com/alert",
          method: "PUT",
          timeoutMs: 750,
          returns: "Ack",
          arguments: [{ name: "msg", type: "String" }],
          visibleTo: ["ops", "sre"],
          domainId: "support",
          approved: false,
        } as unknown as TrackedWebhook,
      ],
    };
    render(<CommandsPage />);
    await screen.findByTestId("commands-wh-row-page_oncall");
    const box = screen.getByTestId("filter-input");
    await expectFilterFindsEveryCell(box, () => screen.getByTestId("commands-functions-list"));
    await expectFilterFindsEveryCell(box, () => screen.getByTestId("commands-webhooks-list"));
  });

  it("says nothing matches when the search empties a list", async () => {
    render(<CommandsPage />);
    await screen.findByTestId("commands-fn-row-refund_order");
    fireEvent.change(screen.getByTestId("filter-input"), { target: { value: "refund" } });
    expect(screen.getByTestId("commands-webhooks-empty")).toHaveTextContent(
      "No webhooks match the filter",
    );
    fireEvent.change(screen.getByTestId("filter-input"), { target: { value: "no-such-command" } });
    expect(screen.getByTestId("commands-functions-empty")).toHaveTextContent(
      "No functions match the filter",
    );
  });
});

// REQ-1159 (amended 2026-11-28): Returns is the shape of the dataset each command returns.
describe("the functions list's Returns", () => {
  const returnsCell = (name: string) => screen.getByTestId(`commands-fn-returns-${name}`);

  it("shows the registered table, a code source's declared columns, or the command's own", async () => {
    ACTIONS = {
      functions: [
        fn("refund_order"),
        {
          ...fn("greet"),
          implKind: "code_command",
          schemaName: "code",
          kind: "query",
          returns: "",
          outputColumns: [
            { name: "name", type: "text" },
            { name: "times", type: "bigint" },
          ],
        } as unknown as TrackedFunction,
        {
          ...fn("enrich"),
          implKind: "http",
          returns: "",
          outputColumns: [
            { name: "id", type: "bigint" },
            { name: "embedding", type: "json" },
          ],
        } as unknown as TrackedFunction,
      ],
      webhooks: [],
    };
    render(<CommandsPage />);
    await screen.findByTestId("commands-fn-row-greet");
    expect(returnsCell("refund_order")).toHaveTextContent(/^public\.orders$/);
    expect(returnsCell("greet")).toHaveTextContent(/^name, times$/);
    expect(returnsCell("greet")).toHaveAttribute("title", "name: text, times: bigint");
    expect(returnsCell("enrich")).toHaveTextContent(/^id, embedding$/);
    expect(returnsCell("enrich")).toHaveAttribute("title", "id: bigint, embedding: json");
    expect(screen.getByTestId("commands-functions-list")).not.toHaveTextContent(/\bdataset\b/);
  });

  it("shows a mutation's result columns, as its statement declares them", async () => {
    ACTIONS = {
      functions: [
        {
          ...fn("close_period"),
          implKind: "statement",
          returns: "",
          outputColumns: null,
          contract: {
            version: "1",
            statement_hash: "h",
            kind: "mutation",
            writes: "periods",
            upsert: false,
            reads: [],
            outputs: [
              { name: "period_id", type: "bigint" },
              { name: "status", type: "text" },
            ],
            arguments: [],
            lineage: {},
            write_select: null,
            broken: null,
          },
        } as unknown as TrackedFunction,
      ],
      webhooks: [],
    };
    render(<CommandsPage />);
    await screen.findByTestId("commands-fn-row-close_period");
    expect(returnsCell("close_period")).toHaveTextContent(/^period_id, status$/);
  });
});

describe("a command's detail is a panel at the right of the lists", () => {
  it("shows nothing until a row is chosen, then that command, one at a time across both lists", async () => {
    render(<CommandsPage />);
    const row = await screen.findByTestId("commands-fn-row-refund_order");
    expect(panel()).toBeNull();
    await userEvent.click(row);
    expect(screen.getByTestId("commands-split-title")).toHaveTextContent("refund_order");
    expect(row).toHaveClass("row-selected");

    // A webhook is in the other list; choosing it swaps the one panel.
    await userEvent.click(screen.getByTestId("commands-wh-row-notify_ops"));
    expect(screen.getByTestId("commands-split-title")).toHaveTextContent("notify_ops");
    expect(row).not.toHaveClass("row-selected");
    expect(screen.getByTestId("commands-wh-row-notify_ops")).toHaveClass("row-selected");
  });

  it("closes by its own close, by Escape, and by the row again", async () => {
    render(<CommandsPage />);
    const row = await screen.findByTestId("commands-fn-row-refund_order");
    await userEvent.click(row);
    await userEvent.click(screen.getByTestId("commands-split-close"));
    expect(panel()).toBeNull();
    await userEvent.click(row);
    await userEvent.keyboard("{Escape}");
    expect(panel()).toBeNull();
    await userEvent.click(row);
    await userEvent.click(row);
    expect(panel()).toBeNull();
  });

  it("puts the command's actions in the panel's head, and no Test", async () => {
    render(<CommandsPage />);
    await userEvent.click(await screen.findByTestId("commands-fn-row-refund_order"));
    const head = within(screen.getByTestId("commands-split-panel"));
    expect(head.getByRole("button", { name: "Edit refund_order" })).toBeInTheDocument();
    expect(head.getByRole("button", { name: "Delete function refund_order" })).toBeInTheDocument();
    // REQ-1159 (amended 2026-11-27): a command is run through its Query it line.
    expect(head.queryByRole("button", { name: "Test" })).toBeNull();
    expect(head.queryByText(/Test as role/)).toBeNull();
  });

  it("shows each argument's kind", async () => {
    ACTIONS = {
      functions: [
        {
          ...fn("refund_order"),
          arguments: [
            { name: "order_id", type: "Int" },
            { name: "input", type: "String", argKind: "result_set" },
          ],
        } as unknown as TrackedFunction,
      ],
      webhooks: [],
    };
    render(<CommandsPage />);
    await userEvent.click(await screen.findByTestId("commands-fn-row-refund_order"));
    expect(
      within(panel()!).getByText("order_id: Int (value), input: String (result set)"),
    ).toBeInTheDocument();
  });
});

describe("a command's Query it line", () => {
  function Opened() {
    const location = useLocation();
    return (
      <pre data-testid="opened">
        {JSON.stringify({ to: location.pathname, state: location.state })}
      </pre>
    );
  }
  const routed = () =>
    render(
      <Routes>
        <Route path="/commands" element={<CommandsPage />} />
        <Route path="*" element={<Opened />} />
      </Routes>,
      { initialEntries: ["/commands?command=refund_order"] },
    );

  it("names each surface the role is served the command on", async () => {
    routed();
    const line = await screen.findByTestId("command-query-links");
    expect(line).toHaveTextContent("Query it");
    for (const surface of ["cypher", "sql", "graphql", "rest", "grpc", "jsonapi"]) {
      expect(within(line).getByTestId(`command-query-${surface}`)).toBeInTheDocument();
    }
    expect(within(line).queryByTestId("command-query-sparql")).toBeNull();
  });

  it("asks for the arguments, then opens that Explore tab with the call, a write not run", async () => {
    routed();
    await userEvent.click(await screen.findByTestId("command-query-sql"));
    await userEvent.type(await screen.findByTestId("command-arg-order_id"), "7");
    await userEvent.click(screen.getByTestId("command-args-open"));
    const opened = JSON.parse((await screen.findByTestId("opened")).textContent ?? "null");
    expect(opened).toEqual({
      to: "/sql",
      state: { sql: "select * from refund_order(7)", autoRun: false },
    });
  });
});

describe("a command's panel, edited", () => {
  it("does not close on Escape while a command is being edited", async () => {
    render(<CommandsPage />);
    await userEvent.click(await screen.findByTestId("commands-fn-row-refund_order"));
    await userEvent.click(screen.getByRole("button", { name: "Edit refund_order" }));
    await userEvent.keyboard("{Escape}");
    expect(screen.getByTestId("commands-split-panel")).toBeInTheDocument();
    expect(within(panel()!).getByText("Save")).toBeInTheDocument();
  });
});

describe("+ Command asks only what a command needs in order to exist", () => {
  it("asks a function for its name, what it calls and its domain, and nothing a command can exist without", async () => {
    render(<CommandsPage />);
    await userEvent.click(await screen.findByTestId("commands-toggle-form"));
    const step = within(panel()!);
    expect(screen.getByTestId("commands-split-title")).toHaveTextContent("New command");
    expect(step.getByLabelText(/^Name/)).toBeInTheDocument();
    expect(step.getByLabelText(/^Source/)).toBeInTheDocument();
    expect(step.getByLabelText(/^Function Name/)).toBeInTheDocument();
    // The server refuses a command that names no domain, so its domain is asked here too.
    expect(step.getByLabelText(/^Domain/)).toBeInTheDocument();
    for (const later of ["Description", "Visible To", "Requires approval"]) {
      expect(step.queryByLabelText(new RegExp(`^${later}`))).toBeNull();
    }
    expect(step.queryByText("Arguments")).toBeNull();
  });

  it("selects the command it created and opens its detail in edit, the rest at defaults", async () => {
    render(<CommandsPage />);
    await userEvent.click(await screen.findByTestId("commands-toggle-form"));
    // Choosing the kind starts the form afresh, so the name is typed after it.
    await userEvent.click(within(panel()!).getByLabelText(/^Type/));
    await userEvent.click(await screen.findByRole("option", { name: "Webhook", hidden: true }));
    await userEvent.type(within(panel()!).getByLabelText(/^Name/), "page_ops");
    await userEvent.type(screen.getByTestId("command-url-input"), "https://hooks.example.com/p");
    saveWebhook.mockImplementation(async () => {
      ACTIONS = { ...ACTIONS, webhooks: [...ACTIONS.webhooks, wh("page_ops")] };
    });
    await userEvent.click(screen.getByTestId("commands-save"));
    await waitFor(() => expect(saveWebhook).toHaveBeenCalled());
    expect(saveWebhook.mock.calls[0][0]).toMatchObject({ name: "page_ops" });
    expect(saveWebhook.mock.calls[0][1]).toBeNull(); // a new one: created, never saved over
    // Selected in its list, and its detail open in edit: the whole form now.
    await waitFor(() =>
      expect(screen.getByTestId("commands-split-title")).toHaveTextContent("page_ops"),
    );
    expect(screen.getByTestId("commands-wh-row-page_ops")).toHaveClass("row-selected");
    expect(within(panel()!).getByLabelText(/^Description/)).toBeInTheDocument();

    // Saved again from its open detail, it is updated by its name.
    saveWebhook.mockClear();
    await userEvent.click(screen.getByRole("button", { name: "Save" }));
    await waitFor(() => expect(saveWebhook).toHaveBeenCalled());
    expect(saveWebhook.mock.calls[0][1]).toBe("page_ops");
  });
});

// REQ-2241: a function and a webhook may share a name; the link names a webhook by its kind.
describe("a command's panel is in the URL, a webhook's by its kind", () => {
  function Where() {
    const location = useLocation();
    return <output data-testid="where">{location.pathname + location.search}</output>;
  }
  const where = () => screen.getByTestId("where").textContent;

  beforeEach(() => {
    ACTIONS = { functions: [fn("notify_ops")], webhooks: [wh("notify_ops")] };
  });

  it("opens the webhook, not the function of its name, and writes its kind", async () => {
    render(
      <>
        <Where />
        <CommandsPage />
      </>,
      { initialEntries: ["/commands"] },
    );
    await userEvent.click(await screen.findByTestId("commands-wh-row-notify_ops"));
    expect(where()).toBe("/commands?command=webhook%3Anotify_ops");
    expect(screen.getByTestId("commands-wh-row-notify_ops")).toHaveClass("row-selected");
    expect(screen.getByTestId("commands-fn-row-notify_ops")).not.toHaveClass("row-selected");
    await userEvent.click(screen.getByTestId("commands-fn-row-notify_ops"));
    expect(where()).toBe("/commands?command=notify_ops");
    expect(screen.getByTestId("commands-fn-row-notify_ops")).toHaveClass("row-selected");
    expect(screen.getByTestId("commands-wh-row-notify_ops")).not.toHaveClass("row-selected");
  });

  it("loads a webhook's link on the webhook and a bare name on the function", async () => {
    const view = render(<CommandsPage />, {
      initialEntries: ["/commands?command=webhook:notify_ops"],
    });
    expect(await screen.findByTestId("commands-wh-row-notify_ops")).toHaveClass("row-selected");
    expect(screen.getByTestId("commands-fn-row-notify_ops")).not.toHaveClass("row-selected");
    view.unmount();
    render(<CommandsPage />, { initialEntries: ["/commands?command=notify_ops"] });
    expect(await screen.findByTestId("commands-fn-row-notify_ops")).toHaveClass("row-selected");
    expect(screen.getByTestId("commands-wh-row-notify_ops")).not.toHaveClass("row-selected");
  });
});

describe("a command column citation's link on the Commands page", () => {
  it("opens the command's Columns section with the column marked and brought into view", async () => {
    ACTIONS = {
      functions: [
        {
          ...fn("monthly_report"),
          outputColumns: [
            { name: "month", type: "varchar" },
            { name: "total", type: "numeric" },
          ],
        } as unknown as TrackedFunction,
      ],
      webhooks: [],
    };
    const scrolled = vi.fn();
    Element.prototype.scrollIntoView = function (this: Element) {
      scrolled(this);
    };
    render(<CommandsPage />, {
      initialEntries: [objectHref("command_column", "command_column:monthly_report:total")],
    });
    const table = await within(await screen.findByTestId("commands-split-panel")).findByTestId(
      "command-columns-table",
    );
    const row = within(table).getByTestId("command-columns-table-col-total");
    expect(row).toHaveAttribute("data-linked", "true");
    expect(row).toHaveClass("row-selected");
    expect(within(table).getByTestId("command-columns-table-col-month")).not.toHaveAttribute(
      "data-linked",
    );
    expect(scrolled).toHaveBeenCalledWith(row);
  });
});
