// Copyright (c) 2026 Kenneth Stott
// Canary: 028fb8c6-ddfa-4a96-b5e3-b2eea7cbd1d6
// Canary: placeholder
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// PanelDuplicate's action as one item of an object's action list (REQ-2277 rule 13).

import { Copy } from "lucide-react";
import type { TFunction } from "i18next";
import type { RowAction } from "./RowMenu";

/**
 * Duplicate as one of an object's actions (RowAction): the item of its row's menu and, drawn by
 * PanelRowActions, the action of its panel's head. `onDuplicate` opens the create form prefilled
 * from the object, as PanelDuplicate's does.
 */
export function duplicateAction(t: TFunction, onDuplicate: () => void): RowAction {
  return {
    id: "duplicate",
    label: t("list.duplicate"),
    icon: <Copy size={14} />,
    onSelect: onDuplicate,
  };
}
