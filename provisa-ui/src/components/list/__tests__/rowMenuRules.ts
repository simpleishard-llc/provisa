// Copyright (c) 2026 Kenneth Stott
// Canary: 8a2cd2a5-460c-4fce-9529-28f069521736
// Canary: placeholder
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2277 rule 13, read from a component's source: a list row's actions are its one `RowMenu`.
// No row (`ListRow`) holds a button, icon button or menu of its own, and no screen draws a row's
// actions cell (`ListActions`) itself: `RowMenu` is that cell.

import { elementSpans, lineOf } from "./emptyStateRules";

export type RowMenuRule = "inline-actions-cell" | "row-control";

export interface RowMenuViolation {
  rule: RowMenuRule;
  /** 1-based line of the offending element. */
  line: number;
}

/** The controls a row may not draw for itself: each is an action, and actions go in the menu. */
const ROW_CONTROLS = ["ActionIcon", "Button", "UnstyledButton", "CloseButton", "Menu"] as const;

export function checkRowMenuRules(source: string): RowMenuViolation[] {
  const out: RowMenuViolation[] = [];
  for (const [start] of elementSpans(source, "ListActions")) {
    out.push({ rule: "inline-actions-cell", line: lineOf(source, start) });
  }
  const rows = elementSpans(source, "ListRow");
  for (const control of ROW_CONTROLS) {
    for (const [start] of elementSpans(source, control)) {
      // `<Menu.Item>` and the like are parts of the `<Menu>` already counted.
      if (source[start + control.length + 1] === ".") continue;
      if (rows.some(([s, e]) => start > s && start < e)) {
        out.push({ rule: "row-control", line: lineOf(source, start) });
      }
    }
  }
  return out.sort((a, b) => a.line - b.line);
}
