// Copyright (c) 2026 SimpleIsHard LLC
// Canary: 0c895e26-7ffb-4de7-ba1f-e15c9581e7e0
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// A table or a column an admin API row names is shown by the name SQL serves it by.

import { describe, expect, it } from "vitest";
import { servedColumn, servedTable, servedTableColumn } from "../servedNames";

const row = {
  domain_id: "pet-store",
  table_name: "get_inventory",
  alias: "inventory",
  column_name: "qty",
  column_alias: "quantity",
};

describe("a row's names", () => {
  it("are its aliases where they are set", () => {
    expect(servedTable(row)).toBe("pet-store.inventory");
    expect(servedTableColumn(row)).toBe("inventory.quantity");
    expect(servedColumn(row)).toBe("pet-store.inventory.quantity");
  });

  it("are its registered names where none is, each on its own", () => {
    expect(servedColumn({ ...row, alias: null })).toBe("pet-store.get_inventory.quantity");
    expect(servedColumn({ ...row, column_alias: null })).toBe("pet-store.inventory.qty");
    expect(servedTableColumn({ ...row, alias: null, column_alias: null })).toBe(
      "get_inventory.qty",
    );
  });
});
