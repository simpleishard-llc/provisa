// Copyright (c) 2026 Kenneth Stott
// Canary: e6e023e5-701a-4afe-86be-f7e92ff12a07
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2367: the Requests page holds 10,000 requests and draws one page of rows; its filter and
// sort run over all of them.

import { afterEach, beforeEach, describe, it, expect, vi } from "vitest";
import { fireEvent, render, screen } from "../../test-utils/render";

vi.mock("../../context/AuthContext", () => ({ useAuth: () => ({ capabilities: [] }) }));

import { RequestsPage } from "../RequestsPage";

const COUNT = 10_000;
const REQUESTS = Array.from({ length: COUNT }, (_, i) => ({
  id: i + 1,
  request_type: "relationship",
  capability: "approve_relationship",
  payload: { id: `rel_${String(i).padStart(5, "0")}` },
  status: "pending",
  rejection_reason: null,
  resolved_by: null,
  created_at: "2026-10-07T10:00:00Z",
  resolved_at: null,
  required_approvals: 1,
  requested_by: `asker_${String(i).padStart(5, "0")}`,
  approvals: [],
  domains: ["sales"],
  waiting_on: ["sales"],
  can_decide: false,
  can_withdraw: false,
  approve_refusal: null,
}));

const json = (body: unknown) =>
  new Response(JSON.stringify(body), {
    status: 200,
    headers: { "Content-Type": "application/json" },
  });

beforeEach(() => {
  vi.stubGlobal(
    "fetch",
    vi.fn(async (url: string) => {
      if (url.includes("/rejection-reasons")) return json({ relationship: [] });
      if (url.includes("/request-delivery")) return json({ delivery: "events" });
      return json(REQUESTS);
    }),
  );
});
afterEach(() => vi.unstubAllGlobals());

const rows = () => document.querySelectorAll("tbody tr.list-row");

describe("REQ-2367 RequestsPage with 10,000 requests", () => {
  it("draws at most one page of rows", async () => {
    render(<RequestsPage />);
    await screen.findByTestId("requests-pager");
    expect(rows().length).toBe(50);
  });

  it("its filter finds a request on a later page", async () => {
    render(<RequestsPage />);
    await screen.findByTestId("requests-pager");
    expect(screen.queryByTestId("request-row-10000")).toBeNull();
    fireEvent.change(screen.getByTestId("filter-input"), { target: { value: "asker_09999" } });
    expect(screen.getByTestId("request-row-10000")).toBeInTheDocument();
  });

  it("its sort orders across pages", async () => {
    render(<RequestsPage />);
    await screen.findByTestId("requests-pager");
    fireEvent.click(screen.getByTestId("requests-sort-id"));
    fireEvent.click(screen.getByTestId("requests-sort-id"));
    expect(rows()[0]).toHaveAttribute("data-testid", "request-row-10000");
    expect(rows().length).toBe(50);
  });
});
