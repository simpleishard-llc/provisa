// Copyright (c) 2026 Kenneth Stott
// Canary: c1d85f36-9e07-4b2a-8f64-7d20ab53e9c8
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-1443 (amended 2026-12-23): the Tables and Views lists' filter by derived tag (derivedTags.ts),
// on the filter box's line. Absent while no table of the list carries one.

import { useTranslation } from "react-i18next";
import { Select } from "../../components/Select";
import type { RegisteredTable } from "../../types/admin";
import { tagChoices } from "./derivedTags";

export function DerivedTagFilter({
  tables,
  value,
  onChange,
}: {
  /** The tables the list holds, before any narrowing. */
  tables: readonly RegisteredTable[];
  /** The tag chosen, "" for none. */
  value: string;
  onChange: (tag: string) => void;
}) {
  const { t } = useTranslation();
  const choices = tagChoices(tables, value);
  if (choices.length === 0) return null;
  return (
    <Select
      size="xs"
      style={{ flex: "0 0 8.5rem" }}
      placeholder={t("tablesPage.tagFilter")}
      aria-label={t("tablesPage.tagFilter")}
      data={choices.map((tag) => ({ value: tag, label: t(`tablesPage.tagName.${tag}`) }))}
      value={value === "" ? null : value}
      onChange={(tag) => onChange(tag === null ? "" : tag)}
      clearable
      comboboxProps={{ withinPortal: true, width: "max-content" }}
      data-testid="tables-tag-filter"
    />
  );
}
