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
// on the filter box's line: an icon opening a menu, so the page's named actions keep their room,
// filled while a tag is chosen. Absent while no table of the list carries one.

import { ActionIcon, Menu } from "@mantine/core";
import { Check, Tags } from "lucide-react";
import { useTranslation } from "react-i18next";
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
  const nameOf = (tag: string) =>
    tag === "" ? t("countStrip.all") : t(`tablesPage.tagName.${tag}`);
  const label =
    value === "" ? t("tablesPage.tagFilter") : `${t("tablesPage.tagFilter")}: ${nameOf(value)}`;
  return (
    <Menu withinPortal position="bottom-start">
      <Menu.Target>
        <ActionIcon
          variant={value === "" ? "subtle" : "filled"}
          size="md"
          title={label}
          aria-label={label}
          data-testid="tables-tag-filter"
        >
          <Tags size={16} />
        </ActionIcon>
      </Menu.Target>
      <Menu.Dropdown>
        <Menu.Label>{t("tablesPage.tagFilter")}</Menu.Label>
        {["", ...choices].map((tag) => (
          <Menu.Item
            key={tag}
            role="menuitemradio"
            aria-checked={tag === value}
            rightSection={tag === value ? <Check size={14} /> : null}
            onClick={() => onChange(tag)}
          >
            {nameOf(tag)}
          </Menu.Item>
        ))}
      </Menu.Dropdown>
    </Menu>
  );
}
