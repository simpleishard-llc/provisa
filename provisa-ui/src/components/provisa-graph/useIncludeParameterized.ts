// Copyright (c) 2026 Kenneth Stott
// Canary: a6e0036d-3ee4-4942-904d-ec823cb4d0b2
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2174 (amended 2026-12-05, PARAMETERIZED TABLES IN GRAPHS): whether the context and data graphs
// draw parameterized tables. Off until the viewer checks it; the choice is the viewer's, kept in the
// browser (lib/browserStorage, whose reads and writes catch the storage's failures), and every graph
// open follows it.

import { useCallback, useEffect, useState } from "react";
import { getStored, setStored } from "../../lib/browserStorage";

const KEY = "graph.includeParameterized";

/** Dispatched on window when the choice changes, so every graph open follows it. */
const CHANGED = "provisa:graph-include-parameterized";

export function useIncludeParameterized(): [boolean, (include: boolean) => void] {
  const [include, setInclude] = useState(() => getStored(KEY) === "true");
  useEffect(() => {
    const follow = (e: Event) => setInclude((e as CustomEvent<boolean>).detail);
    window.addEventListener(CHANGED, follow);
    return () => window.removeEventListener(CHANGED, follow);
  }, []);
  const change = useCallback((next: boolean) => {
    setStored(KEY, String(next));
    window.dispatchEvent(new CustomEvent(CHANGED, { detail: next }));
  }, []);
  return [include, change];
}
