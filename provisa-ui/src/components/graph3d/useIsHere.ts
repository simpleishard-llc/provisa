// Copyright (c) 2026 Kenneth Stott
// Canary: c019dff8-fcb9-4a2a-bf83-5b5d8cf938e8
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2459 (maintainer 2026-12-24): no link of a graph's panel leads to the address already shown,
// where a click does nothing: such a name is drawn as text.

import { useCallback } from "react";
import { useLocation } from "react-router-dom";

const sorted = (search: string) => {
  const params = new URLSearchParams(search);
  params.sort();
  return params.toString();
};

/** Whether ``to`` is the address shown: its page and its parameters, in any order. */
export function useIsHere(): (to: string) => boolean {
  const { pathname, search } = useLocation();
  return useCallback(
    (to: string) => {
      const at = to.indexOf("?");
      const [path, query] = at < 0 ? [to, ""] : [to.slice(0, at), to.slice(at)];
      return path === pathname && sorted(query) === sorted(search);
    },
    [pathname, search],
  );
}
