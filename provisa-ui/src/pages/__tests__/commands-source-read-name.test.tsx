// Copyright (c) 2026 Kenneth Stott
// Canary: 4b8e2d71-9c3a-4f56-a0d7-e15c3b92f846
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-1986 (amended 2026-12-08): on the Commands page, choosing a source read fills in its name,
// the source's name for the operation, and the name cannot be edited. A write operation keeps the
// name the steward gives it.

import { beforeEach, describe, it, expect, vi } from "vitest";
vi.mock("../../hooks/useDefaultReadRoles", () => ({
  useDefaultReadRoles: () => ["viewer"],
  forgetDefaultReadRoles: () => undefined,
}));
import { fireEvent, render, screen, within } from "../../test-utils/render";
import userEvent from "@testing-library/user-event";
import type { Source } from "../../types/admin";

const PETS = {
  id: "pets",
  type: "openapi",
  host: "",
  port: 0,
  database: "",
  path: "spec.json",
  description: "",
  allowedDomains: [],
} as unknown as Source;

const NO_DOMAINS = vi.hoisted(() => ({ domains: [], loading: false, refetch: () => undefined }));
const SOURCES = vi.hoisted(() => ({
  sources: [] as unknown[],
  loading: false,
  refetch: async () => ({ data: { sources: [] } }),
}));
// One function across renders, as the hook's useCallback keeps it.
const OFFER = vi.hoisted(() => async () => [
  { name: "getPetById", comment: "[GET] /pets/{petId}", sourceRead: true },
  { name: "addPet", comment: "[POST] /pets", sourceRead: false },
]);

vi.mock("../../api/actions", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../../api/actions")>()),
  fetchActions: vi.fn(async () => ({ functions: [], webhooks: [] })),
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
  useDomains: () => NO_DOMAINS,
  useAvailableFunctionsLazy: () => OFFER,
}));

import { CommandsPage } from "../CommandsPage";

const panel = () => screen.getByTestId("commands-split-panel");
const nameInput = () => within(panel()).getByLabelText(/^Name/) as HTMLInputElement;

async function choose(testId: string, option: RegExp) {
  fireEvent.click(screen.getByTestId(testId));
  fireEvent.click(await screen.findByRole("option", { name: option, hidden: true }));
}

beforeEach(() => {
  SOURCES.sources = [PETS];
  vi.stubGlobal(
    "fetch",
    vi.fn(async () => new Response("{}", { status: 404 })),
  );
});

describe("+ Command, a source's operation", () => {
  it("fills in a source read's name and locks it", async () => {
    render(<CommandsPage />);
    await userEvent.click(await screen.findByTestId("commands-toggle-form"));
    fireEvent.change(nameInput(), { target: { value: "get_pet" } });
    await choose("command-source-select", /^pets \(openapi\)/);
    await choose("command-function-select", /^getPetById/);

    expect(nameInput().value).toBe("getPetById");
    expect(nameInput().readOnly).toBe(true);
  });

  it("leaves a write operation's name to the steward", async () => {
    render(<CommandsPage />);
    await userEvent.click(await screen.findByTestId("commands-toggle-form"));
    fireEvent.change(nameInput(), { target: { value: "add_a_pet" } });
    await choose("command-source-select", /^pets \(openapi\)/);
    await choose("command-function-select", /^addPet/);

    expect(nameInput().value).toBe("add_a_pet");
    expect(nameInput().readOnly).toBe(false);
  });
});
