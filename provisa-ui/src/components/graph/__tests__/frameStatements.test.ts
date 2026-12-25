// Copyright (c) 2026 Kenneth Stott
// Canary: 0d4b7a52-6c1e-4f38-9a2d-e85f3b10c764
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2176 (amended 2026-12-25): a failed statement that had written model data says that this is
// kept and its graph session writes are not, however the page words the error itself.

import { describe, expect, it } from "vitest";
import { i18nReady } from "../../../i18n";
import { cypherError } from "../frameStatements";

const KEPT =
  "The model data this statement wrote before it failed is kept; " +
  "what it wrote in the graph session is undone.";

describe("the error of a failed Cypher statement", () => {
  it("says the model part is kept where the page words the error by its code", async () => {
    await i18nReady;
    const body = {
      code: "cypher.engine_refused",
      params: { error: "no column" },
      detail: `The engine refused the query: no column ${KEPT}`,
    };
    expect(cypherError(body, 400).error).toBe("The engine refused the query: no column");
    expect(cypherError({ ...body, model_part_kept: true }, 400).error).toBe(
      `The engine refused the query: no column ${KEPT}`,
    );
  });

  it("says it once where the page shows the server's own text", () => {
    const detail = `Internal server error ${KEPT}`;
    expect(cypherError({ detail, model_part_kept: true }, 500).error).toBe(detail);
  });
});
