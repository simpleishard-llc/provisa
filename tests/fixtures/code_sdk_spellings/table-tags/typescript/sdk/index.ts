// Copyright (c) 2026 Kenneth Stott
// Canary: 39b9ad28-bcdc-48c0-bd0d-dee65fcc9952
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

import { table } from "@provisa/sdk";

export interface Row {
  id: number;
  name: string;
}

/** Every row. */
export const rows = table(
  function rows(): Row[] {
    return [];
  },
  { tags: ["technical", "deprecated"] },
);
