// Copyright (c) 2026 Kenneth Stott
// Canary: 3c0f87db-6978-41ef-8f23-97ff4eb7b0af
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

import type { MetricLinks } from "../types/admin";

/** What the server answers of a metric whose panel links to nothing (REQ-2259). */
export function noMetricLinks(expression: string): MetricLinks {
  return {
    termId: null,
    factTableId: null,
    listedDomains: [],
    expressionParts: [{ text: expression, tableId: null, column: null }],
    dimensionColumns: [],
    dependentViews: [],
  };
}
