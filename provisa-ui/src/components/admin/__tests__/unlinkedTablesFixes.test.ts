// Copyright (c) 2026 Kenneth Stott
// Canary: 5566a5ea-0c83-46da-81d4-fec47fc09191
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2141: an Unlinked tables finding offers one fix per relationship that joins its tables as the
// same entity: each it names to mark opens that relationship in edit, and each pair to declare
// opens + Relationship filled. There is no fix that only searches.

import { describe, expect, it, vi } from "vitest";
import type { TFunction } from "i18next";
import i18n from "../../../i18n";
import type { UnlinkedTablesParams } from "../../../api/glossary";
import { unlinkedTablesFixes } from "../termFindings";

const t = i18n.getFixedT("en") as TFunction;

const PET: UnlinkedTablesParams = {
  tables: "pets.dim_pet, pet_store.pets",
  table_ids: "4, 7",
  relationships: [],
  pairs: [
    {
      source: "pets.dim_pet",
      source_table_id: 4,
      source_column: "id",
      target: "pet_store.pets",
      target_table_id: 7,
      target_column: "id",
    },
  ],
};

describe("an Unlinked tables finding's fixes", () => {
  it("offers one create fix per pair the relationships leave apart, filled", () => {
    const navigate = vi.fn();
    const [declare, ...rest] = unlinkedTablesFixes(PET, navigate, t);
    expect(rest).toEqual([]);
    expect(declare.label).toBe("Add pets.dim_pet → pet_store.pets…");
    expect(declare.testId).toBe("glossary-finding-fix-declare-4-7");
    declare.run();
    expect(navigate).toHaveBeenCalledWith(
      "/relationships?add=same-entity&source=4&sourceColumn=id&target=7&targetColumn=id",
    );
  });

  it("offers each relationship to mark by its id, opened in edit", () => {
    const navigate = vi.fn();
    const fixes = unlinkedTablesFixes(
      { ...PET, relationships: ["shelter-breed-to-pets"], pairs: [] },
      navigate,
      t,
    );
    expect(fixes.map((f) => f.label)).toEqual(["Mark shelter-breed-to-pets as same entity…"]);
    fixes[0].run();
    expect(navigate).toHaveBeenCalledWith(
      "/relationships?relationship=shelter-breed-to-pets&section=meaning&edit=1",
    );
  });

  it("offers the relationships to mark before the pairs to declare", () => {
    const fixes = unlinkedTablesFixes({ ...PET, relationships: ["a-to-b"] }, vi.fn(), t);
    expect(fixes.map((f) => f.testId)).toEqual([
      "glossary-finding-fix-mark-a-to-b",
      "glossary-finding-fix-declare-4-7",
    ]);
  });
});
