// Copyright (c) 2026 Kenneth Stott
// Canary: 2b7f40c9-58e1-4d3a-a6f2-c90e1d4b7a35
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2465: an answer of the conversation is put on the agent's page as one of its results, told
// the question and the query it came from; an answer that read none offers nothing.

import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { fireEvent, render, screen, waitFor } from "../../../test-utils/render";
import { AddToPage } from "../AddToPage";

const PROFIT = { result: "profit", sql: "SELECT region, profit FROM finance.profit" };
const RAN = { result: null, sql: "SELECT 1" };

let sent: { url: string; body: unknown }[];
beforeEach(() => {
  sent = [];
  vi.spyOn(globalThis, "fetch").mockImplementation(async (url, init) => {
    sent.push({ url: String(url), body: JSON.parse(init!.body as string) });
    return new Response(JSON.stringify({ name: "profitability" }), { status: 200 });
  });
});
afterEach(() => vi.restoreAllMocks());

describe("adding an answer to the page", () => {
  it("adds the query the answer came from as the widget asked for", async () => {
    const added = vi.fn();
    render(
      <AddToPage
        agent="profitability"
        question="How is profit?"
        offered={[PROFIT, RAN]}
        onAdded={added}
      />,
    );
    expect(screen.getByTestId("agent-add-query-1-table")).toHaveTextContent("query 1");
    fireEvent.click(screen.getByTestId("agent-add-profit-chart"));
    await waitFor(() => expect(added).toHaveBeenCalled());
    expect(sent).toHaveLength(1);
    expect(sent[0].url).toMatch(/\/agent-definitions\/profitability\/pin$/);
    expect(sent[0].body).toEqual({ widget: "chart", ...PROFIT, question: "How is profit?" });
    expect(screen.getByRole("status")).toHaveTextContent("Added to the page.");
  });

  it("offers nothing for an answer that read no query", () => {
    render(<AddToPage agent="profitability" question="Hello" offered={[]} onAdded={() => {}} />);
    expect(screen.queryByTestId("agent-add-to-page")).toBeNull();
  });
});
