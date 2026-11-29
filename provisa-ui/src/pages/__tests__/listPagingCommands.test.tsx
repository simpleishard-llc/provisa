// Copyright (c) 2026 Kenneth Stott
// Canary: 4f00be54-eb7c-42cd-83d9-dcd7c0482377
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2367: the Commands page holds 10,000 functions and 10,000 webhooks and draws one page of
// rows of each; its filter and sort run over all of them.

import { describe, it, expect, vi } from "vitest";
vi.mock("../../hooks/useDefaultReadRoles", () => ({
  useDefaultReadRoles: () => ["viewer"],
  forgetDefaultReadRoles: () => undefined,
}));
import { fireEvent, render, screen } from "../../test-utils/render";
import type { TrackedFunction, TrackedWebhook } from "../../api/actions";

const COUNT = 10_000;
const pad = (i: number) => String(i).padStart(5, "0");
const FUNCTIONS = Array.from(
  { length: COUNT },
  (_, i) =>
    ({
      name: `fn_${pad(i)}`,
      sourceId: "sales-pg",
      schemaName: "public",
      functionName: `fn_${pad(i)}`,
      returns: "public.orders",
      arguments: [],
      visibleTo: ["admin"],
      domainId: "sales",
      description: `function number ${i}`,
      kind: "mutation",
      implKind: "source_procedure",
      binding: {},
      languageBindings: {},
    }) as unknown as TrackedFunction,
);
const WEBHOOKS = Array.from(
  { length: COUNT },
  (_, i) =>
    ({
      name: `wh_${pad(i)}`,
      url: "https://hooks.example.com/ops",
      method: "POST",
      timeoutMs: 5000,
      returns: null,
      inlineReturnType: [],
      arguments: [],
      visibleTo: [],
      domainId: "",
      description: `webhook number ${i}`,
      kind: "mutation",
      approved: true,
    }) as unknown as TrackedWebhook,
);

const NO_SOURCES = vi.hoisted(() => ({ sources: [], loading: false, refetch: () => undefined }));
const NO_DOMAINS = vi.hoisted(() => ({ domains: [], loading: false, refetch: () => undefined }));

vi.mock("../../api/actions", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../../api/actions")>()),
  fetchActions: vi.fn(async () => ({ functions: FUNCTIONS, webhooks: WEBHOOKS })),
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
    capabilities: ["admin", "table_registration"],
    domainAccess: ["*"],
    activeOrgId: "acme",
  }),
}));
vi.mock("../../hooks/useAdminQueries", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../../hooks/useAdminQueries")>()),
  useSources: () => NO_SOURCES,
  useDomains: () => NO_DOMAINS,
}));

import { CommandsPage } from "../CommandsPage";

const rowsOf = (list: string) => screen.getByTestId(list).querySelectorAll("tbody tr.list-row");

describe("REQ-2367 CommandsPage with 10,000 functions and 10,000 webhooks", () => {
  it("draws at most one page of rows of each", async () => {
    render(<CommandsPage />);
    await screen.findByTestId("commands-fn-pager");
    expect(rowsOf("commands-functions-list").length).toBe(50);
    expect(rowsOf("commands-webhooks-list").length).toBe(50);
    expect(screen.getByTestId("commands-wh-pager")).toBeInTheDocument();
  });

  it("its filter finds a function and a webhook on a later page", async () => {
    render(<CommandsPage />);
    await screen.findByTestId("commands-fn-pager");
    expect(screen.queryByTestId("commands-fn-row-fn_09999")).toBeNull();
    fireEvent.change(screen.getByTestId("filter-input"), { target: { value: "fn_09999" } });
    expect(screen.getByTestId("commands-fn-row-fn_09999")).toBeInTheDocument();
    fireEvent.change(screen.getByTestId("filter-input"), { target: { value: "wh_09999" } });
    expect(screen.getByTestId("commands-wh-row-wh_09999")).toBeInTheDocument();
  });

  it("its sort orders across pages", async () => {
    render(<CommandsPage />);
    await screen.findByTestId("commands-fn-pager");
    fireEvent.click(screen.getByTestId("commands-fn-sort-name"));
    fireEvent.click(screen.getByTestId("commands-fn-sort-name"));
    expect(rowsOf("commands-functions-list")[0]).toHaveAttribute(
      "data-testid",
      "commands-fn-row-fn_09999",
    );
    fireEvent.click(screen.getByTestId("commands-wh-sort-name"));
    fireEvent.click(screen.getByTestId("commands-wh-sort-name"));
    expect(rowsOf("commands-webhooks-list")[0]).toHaveAttribute(
      "data-testid",
      "commands-wh-row-wh_09999",
    );
  });
});
