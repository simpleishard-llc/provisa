// Copyright (c) 2026 Kenneth Stott
// Canary: 0c6d9e27-51ab-4f83-b7e4-d3a2f81c6b05
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2434: the follow-ups of Polly's last answer are chosen from what it produced, at most three,
// and never one the reader's role cannot take.

import { describe, it, expect } from "vitest";
import { followUps } from "../followUps";
import type { ToolEvent } from "../../hooks/useMcpChat";

const rows = (row_count: number, total_rows: number, sampled: boolean | null = false) => ({
  row_count,
  total_rows,
  truncated: row_count < total_rows,
  sampled,
});

const sql = (id: string, extra: Partial<ToolEvent> = {}): ToolEvent => ({
  id,
  name: "run_sql",
  running: false,
  error: false,
  client: false,
  ...extra,
});

const ask = (tools: ToolEvent[], more: Partial<Parameters<typeof followUps>[0]> = {}) =>
  followUps({ tools, answer: "", canCreateView: true, ...more });

describe("follow-ups of Polly's last answer (REQ-2434)", () => {
  it("a partial result offers Chart this, Apply to all the data and Save as view", () => {
    expect(ask([sql("a", { rows: rows(100, 2500) })])).toEqual(["chart", "applyAll", "saveView"]);
  });

  it("a whole result offers no Apply to all the data", () => {
    expect(ask([sql("a", { rows: rows(3, 3) })])).toEqual(["chart", "saveView"]);
  });

  it("a sample (its own LIMIT filled, or TABLESAMPLE) offers Apply to all the data", () => {
    expect(ask([sql("a", { rows: rows(100, 100, true) })])).toEqual([
      "chart",
      "applyAll",
      "saveView",
    ]);
  });

  it("a statement not known to be a sample offers no Apply to all the data", () => {
    expect(ask([sql("a", { rows: rows(5, 5, null) })])).toEqual(["chart", "saveView"]);
  });

  it("offers no Save as view to a role that may not create one", () => {
    expect(ask([sql("a", { rows: rows(100, 2500) })], { canCreateView: false })).toEqual([
      "chart",
      "applyAll",
    ]);
  });

  it("a command's result offers no Save as view: it has no statement to save", () => {
    const command = sql("a", { name: "call_command", rows: rows(5, 5) });
    expect(ask([command])).toEqual(["chart"]);
  });

  it("a delivered result (a file, nothing left out of the chat's count) is a whole result", () => {
    expect(
      ask([
        sql("a", { rows: { row_count: 0, total_rows: 9000, truncated: false, sampled: false } }),
      ]),
    ).toEqual(["chart", "saveView"]);
  });

  it("the last data call decides: a failed query she corrected is a result", () => {
    expect(ask([sql("a", { error: true }), sql("b", { rows: rows(4, 4) })])).toEqual([
      "chart",
      "saveView",
    ]);
  });

  it("a failed query that was the last offers Fix it", () => {
    expect(ask([sql("a", { rows: rows(4, 4) }), sql("b", { error: true })])).toEqual(["fix"]);
  });

  it("a helper's call is a part of the work, not the answer's result", () => {
    expect(ask([sql("a", { rows: rows(4, 4) }), sql("helper-1:t0", { error: true })])).toEqual([
      "chart",
      "saveView",
    ]);
  });

  it("a call the browser ran and the reader declined is no error of hers", () => {
    const declined: ToolEvent = { id: "c", name: "navigate", error: true, client: true };
    expect(ask([declined])).toEqual([]);
  });

  it("a query she wrote but did not run offers Run it and Explain it", () => {
    const answer = "Try this:\n\n```sql\nSELECT * FROM orders\n```";
    expect(ask([], { answer })).toEqual(["run", "explain"]);
    expect(ask([], { answer: "```cypher\nMATCH (n) RETURN n\n```" })).toEqual(["run", "explain"]);
  });

  it("a result she ran wins over the query she wrote for it", () => {
    const answer = "```sql\nSELECT 1\n```";
    expect(ask([sql("a", { rows: rows(1, 1) })], { answer })).toEqual(["chart", "saveView"]);
  });

  it("an answer that produced nothing to follow offers nothing", () => {
    expect(ask([{ id: "l", name: "list_tables", running: false, error: false }])).toEqual([]);
    expect(ask([], { answer: "Hello! I am Polly." })).toEqual([]);
  });

  it("a call still running decides nothing", () => {
    expect(ask([sql("a", { running: true })])).toEqual([]);
  });
});
