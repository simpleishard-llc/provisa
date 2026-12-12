// Copyright (c) 2026 Kenneth Stott
// Canary: b183b6c9-01e6-4a45-bb6e-c92312ce9360
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2282: the embedding of each natural_language column, on the Scheduled Tasks page and on the
// table's own page: how far it has got, its last run, its model and service, why it stopped, and
// run now, pause and resume for a caller who manages the column.

import { useState } from "react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { fireEvent, render, screen, waitFor, within } from "../test-utils/render";
import { EmbeddedColumns } from "../components/admin/EmbeddedColumns";
import { FilterInput } from "../components/admin/FilterInput";
import { TableEmbeddingLines } from "../components/embedding/TableEmbeddingLines";
import type { TextEmbedding } from "../hooks/useTextEmbeddings";
import { expectFilterFindsEveryCell } from "../test-utils/listFilter";

const held = vi.hoisted(() => ({
  embeddings: [] as unknown[],
  askedFor: [] as unknown[],
  runNow: vi.fn(),
  setPaused: vi.fn(),
}));

// The table's link (EntityLink) is drawn for who may open the Tables page.
vi.mock("../context/AuthContext", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../context/AuthContext")>()),
  useAuth: () => ({ capabilities: ["table_registration"] }),
}));

vi.mock("../hooks/useTextEmbeddings", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../hooks/useTextEmbeddings")>()),
  useTextEmbeddings: (tableId: number | null) => {
    held.askedFor.push(tableId);
    return { embeddings: held.embeddings, loading: false, error: undefined };
  },
  useManageTextEmbedding: () => ({ runNow: held.runNow, setPaused: held.setPaused }),
}));

const embedding = (over: Partial<TextEmbedding> = {}): TextEmbedding => ({
  tableId: 7,
  domainId: "sales",
  tableName: "notes",
  columnName: "body",
  state: "finished",
  texts: 5000,
  embedded: 4988,
  refused: 12,
  perSecond: 40,
  secondsLeft: null,
  finishedAt: "2026-12-12T15:00:00+00:00",
  added: 30,
  changed: 4,
  removed: 2,
  model: "text-embedding-3-small",
  service: "openai",
  serviceHost: null,
  error: null,
  canManage: true,
  ...over,
});

const row = (name = "notes.body") => screen.getByTestId(`text-embedding-row-${name}`);

beforeEach(() => {
  held.askedFor = [];
  held.runNow.mockReset().mockResolvedValue({ success: true, message: "" });
  held.setPaused.mockReset().mockResolvedValue({ success: true, message: "" });
});

describe("the embedded columns on the Scheduled Tasks page", () => {
  it("shows a finished column with its counts, last run, model and service", () => {
    held.embeddings = [embedding({ serviceHost: "embed.internal" })];
    render(<EmbeddedColumns search="" />);
    expect(row()).toHaveTextContent("notes.body");
    expect(row()).toHaveTextContent("up to date");
    expect(row()).toHaveTextContent("4,988 of 5,000 texts");
    expect(row()).toHaveTextContent("refused by the service: 12");
    expect(row()).toHaveTextContent("30 added, 4 changed, 2 removed");
    expect(row()).toHaveTextContent("text-embedding-3-small");
    expect(row()).toHaveTextContent("openai at embed.internal");
  });

  it("shows how fast a run goes and how long it has left, and cannot be run twice", () => {
    held.embeddings = [embedding({ state: "running", embedded: 1200, secondsLeft: 300 })];
    render(<EmbeddedColumns search="" />);
    expect(row()).toHaveTextContent("1,200 of 5,000 texts");
    expect(row()).toHaveTextContent("40 a second, about 5 minutes left");
    expect(screen.getByTestId("text-embedding-run-notes.body")).toBeDisabled();
    expect(screen.getByTestId("text-embedding-pause-notes.body")).toBeEnabled();
  });

  it("says a slow rate by the minute", () => {
    held.embeddings = [embedding({ state: "running", perSecond: 0.2, secondsLeft: 7200 })];
    render(<EmbeddedColumns search="" />);
    expect(row()).toHaveTextContent("12 a minute, about 2 hours left");
  });

  it("says why a column failed, and why one cannot be embedded", () => {
    held.embeddings = [
      embedding({ state: "failed", error: "the service answered 500" }),
      embedding({ tableId: 8, tableName: "logs", state: "no_key", texts: null, embedded: null }),
    ];
    render(<EmbeddedColumns search="" />);
    expect(screen.getByTestId("text-embedding-problem-notes.body")).toHaveTextContent(
      "the service answered 500",
    );
    expect(screen.getByTestId("text-embedding-problem-logs.body")).toHaveTextContent(
      "declares no primary key",
    );
    expect(within(row("logs.body")).queryByRole("button")).toBeNull();
  });

  it("runs now, pauses and resumes", async () => {
    held.embeddings = [
      embedding(),
      embedding({ tableId: 8, tableName: "reviews", state: "paused" }),
    ];
    render(<EmbeddedColumns search="" />);
    fireEvent.click(screen.getByRole("button", { name: "Run notes.body now" }));
    await waitFor(() => expect(held.runNow).toHaveBeenCalledWith(held.embeddings[0]));
    await waitFor(() =>
      expect(screen.getByRole("button", { name: "Pause notes.body" })).toBeEnabled(),
    );
    fireEvent.click(screen.getByRole("button", { name: "Pause notes.body" }));
    await waitFor(() => expect(held.setPaused).toHaveBeenCalledWith(held.embeddings[0], true));
    expect(screen.queryByTestId("text-embedding-run-reviews.body")).toBeNull();
    fireEvent.click(screen.getByRole("button", { name: "Resume reviews.body" }));
    await waitFor(() => expect(held.setPaused).toHaveBeenCalledWith(held.embeddings[1], false));
  });

  it("says a refusal", async () => {
    held.embeddings = [embedding()];
    held.runNow.mockResolvedValue({
      success: false,
      message: "paused",
      code: "text_embedding.paused",
      params: { column: "notes.body" },
    });
    render(<EmbeddedColumns search="" />);
    fireEvent.click(screen.getByTestId("text-embedding-run-notes.body"));
    expect(await screen.findByTestId("text-embeddings-refusal")).toHaveTextContent(
      "The embedding of notes.body is paused: resume it to run it",
    );
  });

  it("offers no action to a caller who does not manage the column", () => {
    held.embeddings = [embedding({ canManage: false })];
    render(<EmbeddedColumns search="" />);
    expect(within(row()).queryByRole("button")).toBeNull();
  });

  it("lists the columns whose row shows the page's filter", () => {
    held.embeddings = [embedding(), embedding({ tableId: 8, tableName: "reviews" })];
    const { rerender } = render(<EmbeddedColumns search="review" />);
    expect(screen.queryByTestId("text-embedding-row-notes.body")).toBeNull();
    expect(row("reviews.body")).toBeInTheDocument();
    rerender(<EmbeddedColumns search="nothing" />);
    expect(screen.getByTestId("text-embeddings-empty")).toHaveTextContent(
      "No embedded columns match",
    );
  });
});

/** The section under the page's filter, as ScheduledTasks draws it. */
function Filtered() {
  const [search, setSearch] = useState("");
  return (
    <>
      <FilterInput value={search} onChange={setSearch} placeholder="Filter" testId="filter" />
      <EmbeddedColumns search={search} />
    </>
  );
}

it("finds each embedded column by every text its row shows", async () => {
  held.embeddings = [
    embedding({ state: "running", secondsLeft: 300, serviceHost: "embed.internal" }),
    embedding({
      tableId: 8,
      tableName: "logs",
      columnName: "line",
      domainId: "ops",
      state: "no_key",
    }),
  ];
  render(<Filtered />);
  await expectFilterFindsEveryCell(screen.getByTestId("filter"), () =>
    screen.getByTestId("text-embeddings-list"),
  );
});

describe("the line on the table's own page", () => {
  it("says what the Scheduled Tasks page says, of this table's columns", () => {
    held.embeddings = [
      embedding({ state: "running", embedded: 1200, refused: 0, secondsLeft: 300 }),
    ];
    render(<TableEmbeddingLines tableId={7} />);
    expect(held.askedFor).toEqual([7]);
    const line = screen.getByTestId("table-embedding-body");
    for (const said of [
      "Embedding of body:",
      "embedding",
      "1,200 of 5,000 texts",
      "40 a second, about 5 minutes left",
      "last finished",
      "30 added, 4 changed, 2 removed",
      "text-embedding-3-small",
      "openai",
    ])
      expect(line).toHaveTextContent(said);
    expect(line).not.toHaveTextContent("refused");
  });

  it("is not drawn for a table with no embedded column", () => {
    held.embeddings = [];
    render(<TableEmbeddingLines tableId={7} />);
    expect(screen.queryByTestId("table-embedding")).toBeNull();
  });
});
