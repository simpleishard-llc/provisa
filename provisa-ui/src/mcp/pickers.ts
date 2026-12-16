// Copyright (c) 2026 SimpleIsHard LLC
// Canary: b22bd8b8-8c2f-4105-a8ed-199b5b04b633
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

/**
 * REQ-2115: the pickers on screen, as Polly reads and operates them. A picker's options are not in
 * the page while its list is closed, so each standard dropdown (components/Select.tsx) publishes
 * its options and its selection here, keyed by the id of its input, while it is mounted. A native
 * select is read from the page itself. read_screen reports each picker on screen by its accessible
 * name with the options it offers and what it holds; choose picks by an option's visible label.
 */

import { useEffect, useId } from "react";
import { getParsedComboboxData, isOptionsGroup, type ComboboxData } from "@mantine/core";

export interface PickerOption {
  value: string;
  label: string;
  disabled: boolean;
}

export interface PickerState {
  /** Several options can be held at once. */
  multiple: boolean;
  /** Typing into the picker narrows its list. */
  searchable: boolean;
  options: PickerOption[];
  /** The values held, in the order they were picked. */
  selected: string[];
}

const published = new Map<string, PickerState>();

/** The options of a Mantine dropdown's `data`, groups flattened in order. */
export function pickerOptions(data: ComboboxData | undefined): PickerOption[] {
  return getParsedComboboxData(data).flatMap((item) =>
    (isOptionsGroup(item) ? item.items : [item]).map((o) => ({
      value: o.value,
      label: o.label,
      disabled: o.disabled === true,
    })),
  );
}

/** The id a picker's input is published under: its own, else one made for it. */
export function usePickerId(id: string | undefined): string {
  const made = useId();
  return id ?? `picker-${made.replace(/:/g, "")}`;
}

/** Publish the picker whose input has id `id`, while the calling component is mounted. */
export function usePublishedPicker(id: string, state: PickerState): void {
  // By value: the dropdown builds this on every render, and only a change is a new publish.
  const text = JSON.stringify(state);
  useEffect(() => {
    published.set(id, JSON.parse(text) as PickerState);
    return () => {
      published.delete(id);
    };
  }, [id, text]);
}

/** The picker `el` is the input of: a native select read from the page, a standard dropdown from
 * what it published; null for an element that is not a picker. */
export function pickerOf(el: Element): PickerState | null {
  if (el instanceof HTMLSelectElement) {
    const options = [...el.options].map((o) => ({
      value: o.value,
      label: (o.textContent ?? "").trim(),
      disabled: o.disabled,
    }));
    return {
      multiple: el.multiple,
      searchable: false,
      options,
      selected: [...el.selectedOptions].map((o) => o.value),
    };
  }
  return el.id ? (published.get(el.id) ?? null) : null;
}

/** The labels of the values `state` holds. A held value its options no longer list is named by
 * the value itself, as the dropdown's own pill shows it. */
export function selectedLabels(state: PickerState): string[] {
  return state.selected.map((v) => state.options.find((o) => o.value === v)?.label ?? v);
}
