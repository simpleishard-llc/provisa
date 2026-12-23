// Copyright (c) 2026 Kenneth Stott
// Canary: 66fb785d-1219-4484-abae-7341211a91f2
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2277 (amended 2026-12-22, STATUS PILLS SHARE THE FILTER'S LINE): a list's filter box and its
// count strip (CountStrip: All, Active, Withdrawn and the like) on one toolbar line, the strip
// right after the box. In a page header the line takes the filter's track and is centred as one
// (FilterLine.css). filterLineGuard holds every count strip to it.

import type { ReactNode } from "react";
import "./FilterLine.css";

export function FilterLine({
  filter,
  counts,
}: {
  /** The list's FilterInput. */
  filter: ReactNode;
  /** The list's CountStrip, or nothing while the list is not shown (an ERD in its place). */
  counts: ReactNode;
}) {
  // `search-wrap` as well: the header's layout and its checks place and measure the filter's line.
  return (
    <div className="search-wrap filter-line" data-testid="filter-line">
      {filter}
      {counts}
    </div>
  );
}
