// Copyright (c) 2026 Kenneth Stott
// Canary: 610f1c47-c43d-48cb-94a1-77a80d990a9b
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2430: a result says it is a sample only when the run sampled its statement and the sample
// cut the answer short: a statement with its own LIMIT runs as written, and a sample that held
// every row is the whole answer.

import { describe, expect, it } from "vitest";
import { sampleTaken, toStatementResult } from "../statementResults";
import { wrapSampledSql } from "../sqlHelpers";

const answer = (statement: string, n: number) => ({
  statement,
  columns: ["id"],
  column_types: ["integer"],
  rows: Array.from({ length: n }, (_, i) => ({ id: i })),
  warnings: [],
});

describe("the sample a result reports", () => {
  it("is the run's mode and row count when the sample cut the answer", () => {
    const sql = "SELECT id FROM pets";
    const sampled = sampleTaken(sql, "random", 100);
    const r = toStatementResult(answer(wrapSampledSql(sql, "random", 100), 100), sampled);
    expect(r.partial).toBe(true);
    expect(r.sample).toEqual({ mode: "random", rows: 100 });
  });

  it("is none when the sample held every row", () => {
    const sql = "SELECT id FROM pets";
    const r = toStatementResult(
      answer(wrapSampledSql(sql, "first", 100), 12),
      sampleTaken(sql, "first", 100),
    );
    expect(r.sample).toBeNull();
  });

  it("is none for a statement run as written with its own LIMIT", () => {
    const sql = "SELECT id FROM pets LIMIT 5";
    expect(sampleTaken(sql, "first", 100)).toBeNull();
    const r = toStatementResult(answer(wrapSampledSql(sql, "first", 100), 5), null);
    expect(r.partial).toBe(true);
    expect(r.sample).toBeNull();
  });
});
