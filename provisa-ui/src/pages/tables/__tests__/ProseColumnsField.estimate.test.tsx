// Copyright (c) 2026 Kenneth Stott
// Canary: 4d9f2b63-7e1a-4c58-b0d4-6a3e8c1f5b92
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2282 (amended 2026-12-12, ESTIMATE): for a table with a ticked or tagged prose column, the
// form shows how many texts would be embedded, about how long the first run takes, the cost when
// the model's price is set, and the embedding service the text goes to.

import { beforeEach, describe, expect, it, vi } from "vitest";
import { renderInForm as render, screen, waitFor } from "../../../test-utils/render";
import type { EmbeddingEstimate, TextProposal } from "../../../api/admin";
import type { TextColumn, TextTable } from "../proseColumns";

const readEstimate = vi.fn();
vi.mock("../../../hooks/useReadEmbeddingEstimate", () => ({
  useReadEmbeddingEstimate: () => readEstimate,
}));

const { ProseColumnsField } = await import("../ProseColumnsField");

const PROPOSAL: TextProposal = {
  status: "sampled",
  error: null,
  columns: ["body", "summary"].map((name) => ({
    name,
    prose: true,
    reason: "prose",
    values: 100,
    words: 40,
    different: 1,
    found: null,
  })),
  key: ["id"],
  suggestedKey: null,
  updatesFollowed: true,
  suggestedTimestamp: null,
};

const column = (name: string, prose: boolean): TextColumn => ({
  name,
  dataType: "text",
  tags: prose ? ["natural_language"] : undefined,
});

const tickets = (body: boolean, summary: boolean): TextTable => ({
  table: "tickets",
  columns: [
    { name: "id", dataType: "integer", isPrimaryKey: true },
    column("body", body),
    column("summary", summary),
  ],
  proposal: PROPOSAL,
});

const estimate = (over: Partial<EmbeddingEstimate>): EmbeddingEstimate => ({
  status: "counted",
  columns: [
    { name: "body", texts: 1_200_000, tokens: 240_000_000 },
    { name: "summary", texts: 300_000, tokens: 10_000_000 },
  ],
  bound: null,
  perSecond: 500,
  rateMeasured: true,
  pricePerMillionTokens: 0.02,
  model: "text-embedding-3-small",
  service: "openai",
  serviceHost: null,
  ...over,
});

const line = (part: string) => screen.getByTestId(`register-embed-estimate-tickets-${part}`);

function show(table: TextTable, where = { sourceId: "pg", schemaName: "public" }) {
  return render(<ProseColumnsField single tables={[table]} onChange={vi.fn()} where={where} />);
}

beforeEach(() => {
  readEstimate.mockReset().mockResolvedValue(estimate({}));
});

describe("what embedding a table's ticked columns takes", () => {
  it("counts every column once and sums those ticked", async () => {
    const { rerender } = show(tickets(true, true));
    await waitFor(() => expect(line("texts")).toHaveTextContent("Texts to embed: 1,500,000"));
    expect(readEstimate.mock.calls).toEqual([["pg", "public", "tickets", ["body", "summary"]]]);
    expect(line("time")).toHaveTextContent(
      "First run: about 50 minutes at 500 a second, the rate earlier runs of " +
        "text-embedding-3-small measured",
    );
    expect(line("cost")).toHaveTextContent(
      "Cost: about $5.00 for about 250,000,000 tokens at $0.02 a million",
    );
    expect(line("service")).toHaveTextContent("The text is sent to openai");

    // Unticking a column changes the sums at once, with no second count.
    rerender(
      <ProseColumnsField
        single
        tables={[tickets(false, true)]}
        onChange={vi.fn()}
        where={{ sourceId: "pg", schemaName: "public" }}
      />,
    );
    expect(line("texts")).toHaveTextContent("Texts to embed: 300,000");
    expect(line("cost")).toHaveTextContent("about $0.20 for about 10,000,000 tokens");
    expect(readEstimate).toHaveBeenCalledTimes(1);
  });

  it("says a rate no run has measured is assumed, and that no price is set", async () => {
    readEstimate.mockResolvedValue(
      estimate({ rateMeasured: false, perSecond: 100, pricePerMillionTokens: null }),
    );
    show(tickets(true, false));
    await waitFor(() =>
      expect(line("time")).toHaveTextContent(
        "an assumed rate, since no run of text-embedding-3-small has measured one yet",
      ),
    );
    expect(line("cost")).toHaveTextContent(
      "Cost: no price is set for text-embedding-3-small. Set one under AI Models.",
    );
  });

  it("says a price of nothing costs nothing", async () => {
    readEstimate.mockResolvedValue(estimate({ pricePerMillionTokens: 0 }));
    show(tickets(true, false));
    await waitFor(() => expect(line("cost")).toHaveTextContent("Cost: about $0.00"));
  });

  it("says a count is the source's own estimate when counting would be slow", async () => {
    readEstimate.mockResolvedValue(estimate({ status: "estimated" }));
    show(tickets(true, false));
    await waitFor(() =>
      expect(line("texts")).toHaveTextContent(
        "Texts to embed: about 1,200,000, from the source's own estimate of its rows, since " +
          "counting them all would be slow",
      ),
    );
  });

  it("says a table past the bound with no estimate holds more, and times it as a least", async () => {
    readEstimate.mockResolvedValue(estimate({ status: "more_than", bound: 100_000 }));
    show(tickets(true, false));
    await waitFor(() =>
      expect(line("texts")).toHaveTextContent(
        "Texts to embed: at least 1,200,000. The table holds more than 100,000 rows",
      ),
    );
    expect(line("time")).toHaveTextContent("First run: at least");
    expect(line("cost")).toHaveTextContent("Cost: at least");
  });

  it("names the org's own address the text goes to", async () => {
    readEstimate.mockResolvedValue(estimate({ service: "ollama", serviceHost: "gpu.internal" }));
    show(tickets(true, false));
    await waitFor(() => expect(line("service")).toHaveTextContent("ollama at gpu.internal"));
  });

  it("says nothing is embedded without an embedding model", async () => {
    readEstimate.mockResolvedValue(estimate({ status: "no_model", columns: [], service: null }));
    show(tickets(true, false));
    await waitFor(() =>
      expect(line("no-model")).toHaveTextContent(
        "No embedding model is set, so nothing is embedded",
      ),
    );
  });

  it("shows nothing for a table with no ticked column, or with no key", async () => {
    show(tickets(false, false));
    expect(screen.queryByTestId("register-embed-estimate-tickets")).toBeNull();
    const keyless: TextTable = {
      ...tickets(true, true),
      columns: tickets(true, true).columns.map((c) => ({ ...c, isPrimaryKey: false })),
      proposal: { ...PROPOSAL, key: [] },
    };
    show(keyless);
    expect(screen.queryByTestId("register-embed-estimate-tickets")).toBeNull();
    expect(readEstimate).not.toHaveBeenCalled();
  });

  it("says why a count could not be read", async () => {
    readEstimate.mockRejectedValue(new Error("connection refused"));
    show(tickets(true, false));
    await waitFor(() =>
      expect(line("failed")).toHaveTextContent(
        "The texts that would be embedded could not be counted. The reason: connection refused",
      ),
    );
  });

  it("counts the tables one after another, each once, and none let go before its turn", async () => {
    const answers: Array<(e: EmbeddingEstimate) => void> = [];
    readEstimate.mockImplementation(
      () => new Promise<EmbeddingEstimate>((resolve) => answers.push(resolve)),
    );
    const named = (table: string, body: boolean): TextTable => ({
      ...tickets(body, false),
      table,
    });
    const where = { sourceId: "pg", schemaName: "public" };
    const listed = (a: boolean, b: boolean, c: boolean) => (
      <ProseColumnsField
        tables={[named("a", a), named("b", b), named("c", c)]}
        onChange={vi.fn()}
        where={where}
      />
    );
    const { rerender } = render(listed(true, true, true));
    // One count at a time: the second waits for the first.
    await waitFor(() => expect(readEstimate).toHaveBeenCalledTimes(1));
    // b is let go before its turn; a re-tick of a asks nothing new.
    rerender(listed(false, false, true));
    rerender(listed(true, false, true));
    answers[0](estimate({}));
    await waitFor(() => expect(readEstimate).toHaveBeenCalledTimes(2));
    answers[1](estimate({}));
    await waitFor(() =>
      expect(screen.getByTestId("register-embed-estimate-c-texts")).toBeInTheDocument(),
    );
    expect(screen.getByTestId("register-embed-estimate-a-texts")).toBeInTheDocument();
    expect(readEstimate.mock.calls.map((call) => call[2])).toEqual(["a", "c"]);
  });
});
