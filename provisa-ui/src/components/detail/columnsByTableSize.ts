// Copyright (c) 2026 Kenneth Stott
// Canary: 9a62986e-6b8b-4ae3-8925-22671a9d135b
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

/** The height of one row of ColumnsByTable, a table or a column, in pixels. */
export const COLUMNS_ROW_HEIGHT = 26;

/** The height ColumnsByTable scrolls inside: twelve rows and half of the next, which shows
 * there are more. A shorter list takes only its own. */
export const COLUMNS_MAX_HEIGHT = 12.5 * COLUMNS_ROW_HEIGHT;
