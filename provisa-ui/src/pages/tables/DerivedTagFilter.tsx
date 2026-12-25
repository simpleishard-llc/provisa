// Copyright (c) 2026 Kenneth Stott
// Canary: c1d85f36-9e07-4b2a-8f64-7d20ab53e9c8
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-1443 (amended 2026-12-25): the Tables and Views lists' tag menu, on the filter box's line: an
// icon opening a menu, so the page's named actions keep their room. It narrows nothing by itself: a
// choice writes its text into the filter box, or takes it out, and a check marks what the box holds.
// Absent while no table of the list carries a tag.

import { ActionIcon, Menu, ScrollArea } from "@mantine/core";
import { Check, Tags } from "lucide-react";
import { useTranslation } from "react-i18next";
import { Tip } from "../../components/Tip";
import { chooseTag, DERIVED_TAGS, holdsChoice, NOT_GENERATED, tagChoices } from "./derivedTags";

/** The choices the page has words for; an assigned tag is named by its id, as its pill is. */
const WORDED: readonly string[] = [...DERIVED_TAGS, NOT_GENERATED];

export function DerivedTagFilter({
  tags,
  search,
  onSearch,
}: {
  /** The tags of each table the list holds, before any narrowing. */
  tags: readonly (readonly string[])[];
  /** The filter box's text, and its setter. */
  search: string;
  onSearch: (search: string) => void;
}) {
  const { t } = useTranslation();
  const choices = tagChoices(tags);
  if (choices.length === 0) return null;
  const nameOf = (choice: string) =>
    WORDED.includes(choice) ? t(`tablesPage.tagName.${choice}`) : choice;
  const held = choices.filter((choice) => holdsChoice(search, choice));
  const label = [t("tablesPage.tagFilter"), held.map(nameOf).join(", ")].filter(Boolean).join(": ");
  return (
    <Menu withinPortal position="bottom-start">
      <Menu.Target>
        <Tip text={label}>
          <ActionIcon
            variant={held.length === 0 ? "subtle" : "light"}
            size="md"
            aria-label={label}
            data-testid="tables-tag-filter"
          >
            <Tags size={16} />
          </ActionIcon>
        </Tip>
      </Menu.Target>
      <Menu.Dropdown>
        <ScrollArea.Autosize mah="60vh" type="auto">
          {choices.map((choice) => (
            <Menu.Item
              key={choice}
              aria-current={held.includes(choice) ? "true" : undefined}
              rightSection={held.includes(choice) ? <Check size={14} /> : null}
              onClick={() => onSearch(chooseTag(search, choice))}
            >
              {nameOf(choice)}
            </Menu.Item>
          ))}
        </ScrollArea.Autosize>
      </Menu.Dropdown>
    </Menu>
  );
}
