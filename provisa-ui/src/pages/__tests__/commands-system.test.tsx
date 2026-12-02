// Copyright (c) 2026 Kenneth Stott
// Canary: 4559af1f-1038-45db-9b07-de7d744b35c2
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-1008 (amended 2026-12-02): a system command Provisa ships (provisa.<name>) is listed on the
// Commands page marked system, and its definition cannot be edited: its panel offers no Edit,
// Duplicate or Delete, and says why. A registered command keeps all three.

import { beforeEach, describe, it, expect, vi } from "vitest";
// REQ-2365: the org's default read roles, which a role list equal to shows nothing.
vi.mock("../../hooks/useDefaultReadRoles", () => ({
  useDefaultReadRoles: () => ["viewer"],
  forgetDefaultReadRoles: () => undefined,
}));
import { fireEvent, render, screen, within } from "../../test-utils/render";
import userEvent from "@testing-library/user-event";
import type { TrackedFunction, TrackedWebhook } from "../../api/actions";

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
    languageBindings: { python: { name: "refund_order_py" } },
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
const testAction = vi.fn();

vi.mock("../../api/actions", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../../api/actions")>()),
  fetchActions: vi.fn(async () => ACTIONS),
  saveFunction: vi.fn().mockResolvedValue(undefined),
  saveWebhook: (...args: unknown[]) => saveWebhook(...args),
  testAction: (...args: unknown[]) => testAction(...args),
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
    capabilities: ["admin", "table_registration"],
    domainAccess: ["*"],
    activeOrgId: "acme",
  }),
}));

vi.mock("../../hooks/useAdminQueries", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../../hooks/useAdminQueries")>()),
  // The same lists every render: the page reacts to a change of them.
  useSources: () => NO_SOURCES,
  useDomains: () => NO_DOMAINS,
}));

import { CommandsPage } from "../CommandsPage";

const panel = () => screen.getByTestId("commands-split-panel");
const system = (name: string): TrackedFunction =>
  ({
    ...fn(name),
    sourceId: "",
    domainId: "meta",
    kind: "query",
    implKind: "builtin",
    binding: { callable: name },
    visibleTo: ["viewer"],
    arguments: [],
    languageBindings: { graphql: { name: name.replace(".", "_") }, mcp: { exclude: true } },
    system: true,
  }) as unknown as TrackedFunction;

beforeEach(() => {
  ACTIONS = {
    functions: [system("provisa.list_metrics"), fn("refund_order")],
    webhooks: [wh("notify_ops")],
  };
  saveWebhook.mockReset();
  testAction.mockReset();
});

describe("a system command", () => {
  it("is marked system in the list; a registered command is not", async () => {
    render(<CommandsPage />);
    const row = await screen.findByTestId("commands-fn-row-provisa.list_metrics");
    expect(within(row).getByTestId("commands-fn-system-provisa.list_metrics")).toHaveTextContent(
      "System",
    );
    const registered = screen.getByTestId("commands-fn-row-refund_order");
    expect(within(registered).queryByText("System")).toBeNull();
  });

  it("offers no Edit, Duplicate or Delete, and says its definition cannot be edited", async () => {
    render(<CommandsPage />);
    fireEvent.click(await screen.findByTestId("commands-fn-row-provisa.list_metrics"));
    const held = panel();
    expect(within(held).getByTestId("command-system-note")).toHaveTextContent(
      "Its definition cannot be edited",
    );
    expect(within(held).queryByRole("button", { name: "Edit provisa.list_metrics" })).toBeNull();
    expect(within(held).queryByRole("button", { name: "Duplicate" })).toBeNull();
    expect(within(held).queryByTestId("command-delete-fn-provisa.list_metrics")).toBeNull();
  });

  it("leaves a registered command editable", async () => {
    render(<CommandsPage />);
    await userEvent.click(await screen.findByTestId("commands-fn-row-refund_order"));
    const held = panel();
    expect(within(held).getByRole("button", { name: "Edit refund_order" })).toBeInTheDocument();
    expect(within(held).getByRole("button", { name: "Duplicate" })).toBeInTheDocument();
    expect(within(held).queryByTestId("command-system-note")).toBeNull();
  });
});
