// Copyright (c) 2026 Kenneth Stott
// Canary: d43cbaba-7e7d-4d5c-ac45-2d9324af9018
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

import type { Relationship } from "../../types/admin";

/** What a relationship joins, by the tables' and columns' names. */
export const relationshipEnds = (r: Relationship): string =>
  `${r.sourceTableName}.${r.sourceColumn} \u2192 ${r.targetTableName}.${r.targetColumn}`;
