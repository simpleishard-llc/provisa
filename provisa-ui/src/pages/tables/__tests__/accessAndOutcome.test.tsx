// Copyright (c) 2026 Kenneth Stott
// Canary: 65e7b4b1-07a0-4d63-84b6-d09604c9dd9a
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.
// REQ-2340: from the names other domains list, a reader asks for columns; whoever a suggestion went
// to records what came of it.

import { beforeEach, describe, expect, it, vi } from "vitest";
import { fireEvent, render, screen, waitFor, within } from "../../../test-utils/render";
import userEvent from "@testing-library/user-event";
import type { AccessRequestInput, RaisedRequest } from "../../../api/accessRequests";
import type { Suggestion } from "../../../api/productSuggestions";

const api = vi.hoisted(() => ({
  requestAccess: vi.fn<(input: AccessRequestInput) => Promise<RaisedRequest[]>>(),
  list: vi.fn<() => Promise<Suggestion[]>>(),
  record: vi.fn<(id: number, decided: unknown) => Promise<Suggestion>>(),
}));
vi.mock("../../../api/accessRequests", async (original) => ({
  ...(await original<typeof import("../../../api/accessRequests")>()),
  requestAccess: (input: AccessRequestInput) => api.requestAccess(input),
}));
vi.mock("../../../api/productSuggestions", async (original) => ({
  ...(await original<typeof import("../../../api/productSuggestions")>()),
  tableSuggestions: () => api.list(),
  recordOutcome: (id: number, decided: unknown) => api.record(id, decided),
}));
vi.mock("../../../context/AuthContext", () => ({
  useAuth: () => ({ availableRoles: [{ id: "data_buyer" }] }),
}));
vi.mock("../../../hooks/useAdminQueries", () => ({
  useDataProducts: () => ({
    dataProducts: [
      { id: "c360", domainId: "sales", name: "Customer 360" },
      { id: "other", domainId: "hr", name: "Other" },
    ],
  }),
}));

import { ListedNamesBlock } from "../ListedNamesBlock";
import { TableSuggestionsModal } from "../TableSuggestions";

const LISTED = [
  { domainId: "sales", tableName: "orders", columnNames: ["id", "amount"] },
  { domainId: "ops", tableName: "jobs", columnNames: ["id"] },
] as unknown as Parameters<typeof ListedNamesBlock>[0]["listed"];

const SUGGESTION: Suggestion = {
  id: 4,
  domain_id: "sales",
  tables: ["orders"],
  reason: "churn",
  suggested_by: "eve",
  recipients: ["ben"],
  created_at: "2026-12-01T00:00:00Z",
  outcome: null,
  product_id: null,
  decline_reason: null,
  decided_by: null,
  decided_at: null,
};

async function choose(control: HTMLElement, option: string) {
  await userEvent.click(control);
  // The dropdown is mid-transition in jsdom, so its options are queried hidden.
  await userEvent.click(await screen.findByRole("option", { name: option, hidden: true }));
}

beforeEach(() => {
  api.requestAccess.mockReset();
  api.list.mockReset().mockResolvedValue([SUGGESTION]);
  api.record.mockReset();
});

describe("requesting access to listed columns", () => {
  it("asks for a new role and the columns of two domains in one form", async () => {
    api.requestAccess.mockResolvedValue([
      { id: 1, request_type: "role", status: "pending", payload: {} },
      { id: 2, request_type: "columns", status: "held", payload: { domain_id: "sales" } },
    ]);
    render(<ListedNamesBlock listed={LISTED} />);
    fireEvent.click(screen.getByTestId("request-access-sales.orders"));
    await choose(await screen.findByTestId("request-access-columns"), "ops.jobs.id");
    await choose(screen.getByTestId("request-access-for"), "A new role");
    fireEvent.click(screen.getByTestId("request-access-send"));
    expect(api.requestAccess).not.toHaveBeenCalled(); // the role's name and the reason are asked
    await userEvent.type(screen.getByTestId("request-access-new-role"), "churn");
    await userEvent.type(screen.getByTestId("request-access-reason"), "churn study");
    fireEvent.click(screen.getByTestId("request-access-send"));
    const done = await screen.findByTestId("request-access-sent");
    expect(api.requestAccess).toHaveBeenCalledWith({
      reason: "churn study",
      new_role: "churn",
      columns: [
        { domain_id: "sales", table_name: "orders", column_name: "id" },
        { domain_id: "sales", table_name: "orders", column_name: "amount" },
        { domain_id: "ops", table_name: "jobs", column_name: "id" },
      ],
    });
    expect(done).toHaveTextContent("Request #1 asks for the role.");
    expect(done).toHaveTextContent("data stewards of sales once the role is approved");
  });

  it("asks for columns for a role the reader holds", async () => {
    api.requestAccess.mockResolvedValue([]);
    render(<ListedNamesBlock listed={LISTED} />);
    fireEvent.click(screen.getByTestId("request-access-ops.jobs"));
    await choose(await screen.findByTestId("request-access-roles"), "data_buyer");
    await userEvent.type(screen.getByTestId("request-access-reason"), "why");
    fireEvent.click(screen.getByTestId("request-access-send"));
    await waitFor(() =>
      expect(api.requestAccess).toHaveBeenCalledWith({
        reason: "why",
        roles: ["data_buyer"],
        columns: [{ domain_id: "ops", table_name: "jobs", column_name: "id" }],
      }),
    );
  });
});

describe("recording what came of a suggestion", () => {
  const open = async () => {
    render(
      <TableSuggestionsModal
        table={{ domainId: "sales", tableName: "orders" }}
        onClose={() => {}}
      />,
    );
    fireEvent.click(await screen.findByTestId("suggestion-4-decide"));
  };

  it("names the product its tables were added to, one of the domain's", async () => {
    api.record.mockResolvedValue({ ...SUGGESTION, outcome: "added", product_id: "c360" });
    await open();
    await choose(screen.getByTestId("suggestion-4-outcome"), "Added to a product");
    await choose(await screen.findByTestId("suggestion-4-product"), "Customer 360");
    expect(screen.queryByRole("option", { name: "Other", hidden: true })).toBeNull();
    fireEvent.click(screen.getByTestId("suggestion-4-record"));
    const row = await screen.findByTestId("table-suggestion-4");
    await waitFor(() => expect(within(row).getByText("c360")).toBeInTheDocument());
    expect(api.record).toHaveBeenCalledWith(4, { outcome: "added", product_id: "c360" });
    expect(screen.queryByTestId("suggestion-4-decide")).toBeNull();
  });

  it("declines only with a reason", async () => {
    api.record.mockResolvedValue({ ...SUGGESTION, outcome: "declined", decline_reason: "no" });
    await open();
    await choose(screen.getByTestId("suggestion-4-outcome"), "Declined");
    fireEvent.click(screen.getByTestId("suggestion-4-record"));
    expect(api.record).not.toHaveBeenCalled();
    await userEvent.type(await screen.findByTestId("suggestion-4-decline-reason"), "no");
    fireEvent.click(screen.getByTestId("suggestion-4-record"));
    await waitFor(() =>
      expect(api.record).toHaveBeenCalledWith(4, { outcome: "declined", reason: "no" }),
    );
  });
});
