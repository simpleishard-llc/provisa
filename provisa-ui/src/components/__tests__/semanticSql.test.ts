// Copyright (c) 2026 Kenneth Stott
// Canary: 48544f5e-bffd-41a1-8070-940b394bf5ad
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// What a SQL editor offers as a statement is typed: the model's domains, their tables and columns by
// the names they are served under, and semantic SQL's own words.

import { describe, expect, it } from "vitest";
import {
  CompletionContext,
  type Completion,
  type CompletionResult,
  type CompletionSource,
} from "@codemirror/autocomplete";
import { EditorState } from "@codemirror/state";
import { completedNames, semanticSql, type CompletedTable } from "../semanticSql";

const column = (computedSqlAlias: string, nativeFilterType: string | null = null) => ({
  computedSqlAlias,
  nativeFilterType,
});

const PETS: CompletedTable = {
  sqlSchema: "pet_store",
  sqlName: "pets",
  columns: [column("id"), column("species"), column("status", "query")],
};
const TABLES: CompletedTable[] = [
  PETS,
  { sqlSchema: "shelter", sqlName: "animals", columns: [column("name")] },
  { sqlSchema: null, sqlName: null, columns: [column("unserved")] },
];

/** What the editor offers at the end of ``text``. */
async function offered(text: string, tables = TABLES): Promise<Completion[]> {
  const state = EditorState.create({ doc: text, extensions: [semanticSql(tables)] });
  const at = new CompletionContext(state, text.length, false);
  const sources = state.languageDataAt<CompletionSource>("autocomplete", text.length);
  const results = await Promise.all(sources.map((source) => source(at)));
  return results.filter((r): r is CompletionResult => r !== null).flatMap((r) => [...r.options]);
}
const labels = async (text: string, tables = TABLES) =>
  (await offered(text, tables)).map((o) => o.label);

describe("the model's names in a SQL editor", () => {
  it("offers each domain by its SQL name", async () => {
    expect(await labels("select * from pet")).toEqual(
      expect.arrayContaining(["pet_store", "shelter"]),
    );
  });

  it("offers a domain's tables after its name, and no other's", async () => {
    expect(await labels("select * from pet_store.")).toEqual(["pets"]);
    expect(await labels("select * from pet_store.pe")).toEqual(["pets"]);
    expect(await labels("select * from pet_store.pets")).toEqual(["pets"]);
  });

  it("offers a table's columns by its alias", async () => {
    const text = "select p. from pet_store.pets p";
    const state = EditorState.create({ doc: text, extensions: [semanticSql(TABLES)] });
    const at = new CompletionContext(state, "select p.".length, false);
    const sources = state.languageDataAt<CompletionSource>("autocomplete", at.pos);
    const results = await Promise.all(sources.map((source) => source(at)));
    const names = results.flatMap((r) => (r ? r.options.map((o) => o.label) : []));
    expect(names).toEqual(expect.arrayContaining(["id", "species", "status", "_nf_status"]));
  });

  it("offers nothing of a table no build serves", () => {
    expect(completedNames(TABLES)).not.toHaveProperty("null");
    expect(JSON.stringify(completedNames(TABLES))).not.toContain("unserved");
  });

  it("offers the domain where a table shares its name", () => {
    const shared = { sqlSchema: "other", sqlName: "pet_store", columns: [column("x")] };
    expect(completedNames([PETS, shared])["pet_store"]).toHaveProperty("pets");
  });
});

describe("semantic SQL's words in a SQL editor", () => {
  it("offers what Provisa serves, PIVOT among it", async () => {
    expect(await labels("select * from t pi")).toEqual(
      expect.arrayContaining(["select", "pivot", "unpivot", "merge", "date_trunc", "jsonb"]),
    );
  });

  it("offers no statement Provisa refuses and no catalog word", async () => {
    const names = await labels("p");
    for (const word of ["create", "vacuum", "copy", "grant", "parameter_specific_name"])
      expect(names).not.toContain(word);
  });
});
