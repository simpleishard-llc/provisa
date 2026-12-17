// Copyright (c) 2026 Kenneth Stott
// Canary: e31cd25d-2b9d-4ce1-8189-733e6b84afee
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

/**
 * REQ-2277 (amended 2026-12-16): the fields that make a dialog a form, so it never closes on a
 * click outside it. A field a person types or picks a value into; a picker's search box
 * (`type="search"`) and the choice controls of a confirmation (checkbox, radio, button) are not.
 */
const FORM_FIELDS = [
  "textarea",
  "select",
  "[contenteditable='true']",
  "input:not([type='hidden']):not([type='search']):not([type='checkbox']):not([type='radio'])" +
    ":not([type='button']):not([type='submit']):not([type='reset']):not([type='image'])",
].join(", ");

/** Whether the dialog's content is a form: it holds a field a person enters a value into. */
export function isFormContent(content: HTMLElement | null): boolean {
  return content !== null && content.querySelector(FORM_FIELDS) !== null;
}
