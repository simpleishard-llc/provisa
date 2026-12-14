// Copyright (c) 2026 Kenneth Stott
// Canary: 76f77efd-37b4-470c-8ee4-a7632574b65a
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

import { describe, it, expect } from "vitest";
import { displayMvName } from "../components/admin/mvDisplay";

// Regression: the Materialized Store "View" column showed the internal registry id
// `view-<schema>.<alias>` (e.g. "view-views.test") instead of the alias the user typed ("test").
describe("displayMvName", () => {
  it("strips the view- prefix and the schema so the user's alias shows", () => {
    expect(displayMvName("view-views.test")).toBe("test");
    expect(displayMvName("view-org_acme_mv_cache.test")).toBe("test");
  });

  it("only strips a leading prefix, not embedded occurrences", () => {
    expect(displayMvName("view-views.my-view-test")).toBe("my-view-test");
  });

  it("leaves ids without the prefix unchanged (join/auto MVs)", () => {
    expect(displayMvName("orders_customers_join")).toBe("orders_customers_join");
  });
});
