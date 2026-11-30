// Copyright (c) 2026 Kenneth Stott
// Canary: 2f7a9c41-8d3e-4b06-91e5-6c0b4a8d2f17
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2277 rule 4: a significant dialog has a deep link. The dialog is open while the URL holds its
// parameter, and the parameter's value is what it shows (an object's id, or `open`), so a reload
// or the same address in a new tab opens it with the same state. Opening and closing are history
// entries; the dialog moving to another state replaces the entry.

import { useCallback } from "react";
import { useSearchParams } from "react-router-dom";

/** The value of a dialog that shows nothing the URL needs to name beyond being open. */
export const OPEN = "open";

export interface DialogParam {
  /** What the URL names for the dialog; null while it is closed. */
  value: string | null;
  /** Opens the dialog on `value`, setting `withParams` beside it (another parameter it is read with). */
  open: (value?: string, withParams?: Readonly<Record<string, string>>) => void;
  /** The dialog shows `value` in place of what it showed. */
  replace: (value: string) => void;
  /** Closes the dialog, dropping `withParams` set beside it. */
  close: (withParams?: readonly string[]) => void;
}

export function useDialogParam(param: string): DialogParam {
  const [params, setParams] = useSearchParams();
  const change = useCallback(
    (edit: (next: URLSearchParams) => void, replace: boolean) =>
      setParams(
        (current) => {
          const next = new URLSearchParams(current);
          edit(next);
          return next;
        },
        { replace },
      ),
    [setParams],
  );
  return {
    value: params.get(param),
    open: useCallback(
      (value = OPEN, withParams = {}) =>
        change((p) => {
          for (const [name, v] of Object.entries(withParams)) p.set(name, v);
          p.set(param, value);
        }, false),
      [change, param],
    ),
    replace: useCallback(
      (value: string) => change((p) => p.set(param, value), true),
      [change, param],
    ),
    close: useCallback(
      (withParams: readonly string[] = []) =>
        change((p) => {
          p.delete(param);
          for (const name of withParams) p.delete(name);
        }, false),
      [change, param],
    ),
  };
}
