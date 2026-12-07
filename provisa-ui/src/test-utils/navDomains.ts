// Copyright (c) 2026 Kenneth Stott
// Canary: 951de712-8fa6-4178-92ef-9a63bf39c0fe
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// The navbar Domains filter as a test drives it: one shared selection every useDomainFilter call
// reads, so a page sees a change made by the test (navDomains.set, inside act) or by the page itself
// (ensureDomainChecked, its bring-in). Mock the context with it:
//   vi.mock("<path>/context/DomainFilterContext", async () => ({
//     useDomainFilter: (await import("<path>/test-utils/navDomains")).useNavDomainFilter,
//   }));

import { useSyncExternalStore } from "react";

interface Nav {
  domains: string[];
  checked: ReadonlySet<string>;
}

let state: Nav = { domains: [], checked: new Set() };
const listeners = new Set<() => void>();

function publish(next: Nav) {
  state = next;
  for (const l of listeners) l();
}

export const navDomains = {
  /** The role's domains and those checked; none checked, or all, is no narrowing. */
  set(domains: string[], checked: string[]) {
    publish({ domains, checked: new Set(checked) });
  },
  reset() {
    publish({ domains: [], checked: new Set() });
  },
  checked(): ReadonlySet<string> {
    return state.checked;
  },
};

function subscribe(listener: () => void) {
  listeners.add(listener);
  return () => {
    listeners.delete(listener);
  };
}

export function useNavDomainFilter() {
  const nav = useSyncExternalStore(subscribe, () => state);
  return {
    domains: nav.domains,
    checkedDomains: nav.checked,
    domainsEnabled: true,
    ensureDomainChecked: (d: string) => {
      if (!state.checked.has(d)) publish({ ...state, checked: new Set([...state.checked, d]) });
    },
  };
}
