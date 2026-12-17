// Copyright (c) 2026 SimpleIsHard LLC
// Canary: 82c0dada-2d28-4ffd-8f73-4caa10d9006f
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2174 (amended 2026-12-05 and 2026-12-17): a graph's Include checkbox -- parameterized tables,
// views -- off until the viewer checks it; the choice is the viewer's, kept in the browser
// (lib/browserStorage, whose reads and writes catch the storage's failures), and every graph open
// follows it.

import { useCallback, useEffect, useState } from "react";
import { getStored, setStored } from "../../lib/browserStorage";

/** The choice kept under ``key``; on a change, ``changed`` is dispatched on window so every graph
 * open follows it. */
export function useIncludeChoice(
  key: string,
  changed: string,
): [boolean, (include: boolean) => void] {
  const [include, setInclude] = useState(() => getStored(key) === "true");
  useEffect(() => {
    const follow = (e: Event) => setInclude((e as CustomEvent<boolean>).detail);
    window.addEventListener(changed, follow);
    return () => window.removeEventListener(changed, follow);
  }, [changed]);
  const change = useCallback(
    (next: boolean) => {
      setStored(key, String(next));
      window.dispatchEvent(new CustomEvent(changed, { detail: next }));
    },
    [key, changed],
  );
  return [include, change];
}
