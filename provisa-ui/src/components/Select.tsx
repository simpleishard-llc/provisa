// Copyright (c) 2026 Kenneth Stott
// Canary: 73731313-0a8b-4a7d-a1ef-56c4c66d0885
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// The standard dropdowns (REQ-2367). Every single select, data multi-select, autocomplete and tag
// input in the UI goes through these: each shows at most DROPDOWN_LIMIT options at once, the first
// matches of what is typed, and when more match it says so as the last row of the list, so typing
// narrows them; a select or data multi-select holding more than that takes typing even when its
// caller did not ask for search. The limit is not a prop: no caller can raise or turn it off
// (src/components/__tests__/dropdownGuard.test.ts).

import {
  Autocomplete as MantineAutocomplete,
  MultiSelect as MantineMultiSelect,
  Select as MantineSelect,
  TagsInput as MantineTagsInput,
  Text,
  defaultOptionsFilter,
  getParsedComboboxData,
  isOptionsGroup,
} from "@mantine/core";
import type {
  ComboboxLikeRenderOptionInput,
  ComboboxParsedItem,
  ComboboxStringItem,
  OptionsFilter,
} from "@mantine/core";
import { useState, type ComponentProps, type ReactNode } from "react";
import { useTranslation } from "react-i18next";
import { pickerOptions, usePickerId, usePublishedPicker } from "../mcp/pickers";

/** The most options any dropdown shows at once. */
export const DROPDOWN_LIMIT = 100;

/** The value of the list's last row, which says how many more match than are shown. */
export const MORE_MATCH_VALUE = "\u0000provisa-more-match";

function countOptions(items: ComboboxParsedItem[]): number {
  return items.reduce((n, item) => n + (isOptionsGroup(item) ? item.items.length : 1), 0);
}

/** The first `n` options, in order; a group cut short keeps its heading with what fits. */
function firstOptions(items: ComboboxParsedItem[], n: number): ComboboxParsedItem[] {
  const shown: ComboboxParsedItem[] = [];
  let left = n;
  for (const item of items) {
    if (left === 0) break;
    if (isOptionsGroup(item)) {
      const kept = item.items.slice(0, left);
      shown.push({ group: item.group, items: kept });
      left -= kept.length;
    } else {
      shown.push(item);
      left -= 1;
    }
  }
  return shown;
}

/** The caller's filter (or Mantine's default) with the shared limit applied over it. */
function useLimitedFilter(filter: OptionsFilter | undefined): OptionsFilter {
  const { t } = useTranslation();
  return ({ options, search }) => {
    const matches = (filter ?? defaultOptionsFilter)({ options, search, limit: Infinity });
    const total = countOptions(matches);
    if (total <= DROPDOWN_LIMIT) return matches;
    return [
      ...firstOptions(matches, DROPDOWN_LIMIT),
      {
        value: MORE_MATCH_VALUE,
        label: t("dropdown.moreMatch", { count: total - DROPDOWN_LIMIT }),
        disabled: true,
      },
    ];
  };
}

/** Whether a picker takes typing: always when it holds more options than DROPDOWN_LIMIT, since
 * typing is the only way to reach the rest (REQ-2367); otherwise as the caller asked. */
function searchableFor(
  data: ComponentProps<typeof MantineSelect>["data"],
  searchable: boolean | undefined,
): boolean {
  return searchable === true || countOptions(getParsedComboboxData(data)) > DROPDOWN_LIMIT;
}

/** The caller's option renderer, which never sees the "more match" row. Without one, Mantine's
 * own rendering (and its check icon) is kept: the row is then its label, shown disabled. */
function withMoreRow<I extends ComboboxLikeRenderOptionInput<ComboboxStringItem>>(
  render: ((input: I) => ReactNode) | undefined,
) {
  if (!render) return undefined;
  return (input: I) => {
    if (input.option.value !== MORE_MATCH_VALUE) return render(input);
    // useLimitedFilter builds this row with its label; Autocomplete and TagsInput type their
    // options without one.
    if (!("label" in input.option) || typeof input.option.label !== "string") {
      throw new Error("the more-match row has no label");
    }
    return input.option.label;
  };
}

/** A hand-built list's footer when more match than it draws (put it in a Combobox.Footer). */
export function MoreMatch({ count }: { count: number }) {
  const { t } = useTranslation();
  return (
    <Text size="xs" c="dimmed" data-testid="dropdown-more-match">
      {t("dropdown.moreMatch", { count })}
    </Text>
  );
}

type Limited<P> = Omit<P, "limit">;

export function Select({
  filter,
  renderOption,
  id,
  onChange,
  ...props
}: Limited<ComponentProps<typeof MantineSelect>>) {
  // REQ-2115: published for Polly (mcp/pickers.ts): its options, and what it holds, controlled or
  // not (an uncontrolled one's choice is kept here as Mantine reports it).
  const pickerId = usePickerId(id);
  const [own, setOwn] = useState(props.defaultValue ?? null);
  const held = props.value !== undefined ? props.value : own;
  const searchable = searchableFor(props.data, props.searchable);
  usePublishedPicker(pickerId, {
    multiple: false,
    searchable,
    options: pickerOptions(props.data),
    selected: held === null ? [] : [held],
  });
  return (
    <MantineSelect
      {...props}
      searchable={searchable}
      id={pickerId}
      onChange={(value, option) => {
        setOwn(value);
        onChange?.(value, option);
      }}
      filter={useLimitedFilter(filter)}
      renderOption={withMoreRow(renderOption)}
    />
  );
}

/** Mantine's multi-select, taking its `data` shape. Pickers that list ids and labels use the
 * standard MultiSelect (./MultiSelect), which is built on this. */
export function DataMultiSelect({
  filter,
  renderOption,
  id,
  onChange,
  ...props
}: Limited<ComponentProps<typeof MantineMultiSelect>>) {
  // REQ-2115: published for Polly (mcp/pickers.ts), as Select is.
  const pickerId = usePickerId(id);
  const [own, setOwn] = useState(props.defaultValue ?? []);
  const searchable = searchableFor(props.data, props.searchable);
  usePublishedPicker(pickerId, {
    multiple: true,
    searchable,
    options: pickerOptions(props.data),
    selected: props.value !== undefined ? props.value : own,
  });
  return (
    <MantineMultiSelect
      {...props}
      searchable={searchable}
      id={pickerId}
      onChange={(value) => {
        setOwn(value);
        onChange?.(value);
      }}
      filter={useLimitedFilter(filter)}
      renderOption={withMoreRow(renderOption)}
    />
  );
}

export function Autocomplete({
  filter,
  renderOption,
  ...props
}: Limited<ComponentProps<typeof MantineAutocomplete>>) {
  return (
    <MantineAutocomplete
      {...props}
      filter={useLimitedFilter(filter)}
      renderOption={withMoreRow(renderOption)}
    />
  );
}

export function TagsInput({
  filter,
  renderOption,
  ...props
}: Limited<ComponentProps<typeof MantineTagsInput>>) {
  return (
    <MantineTagsInput
      {...props}
      filter={useLimitedFilter(filter)}
      renderOption={withMoreRow(renderOption)}
    />
  );
}
