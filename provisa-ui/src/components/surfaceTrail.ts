// Copyright (c) 2026 Kenneth Stott
// Canary: 9e4c2f71-6b3a-4d58-a0e2-7c1d5b8f3a96
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2277 rule 15: where a work surface stands in the navigation, the breadcrumb of its header.

import { NAV_BAR, NAV_GROUPS } from "./navGroups";

export interface SurfaceTrail {
  /** The section's label key, or null for a page the bar links to directly. */
  section: string | null;
  page: { to: string; labelKey: string };
}

const under = (pathname: string, to: string) => pathname === to || pathname.startsWith(`${to}/`);

/** The section and page of the navigation a route stands in: the header's breadcrumb. Every
 *  work-surface route has one (workSurfaceHeaderGuard.test.ts), so a route without is an error. */
export function surfaceTrail(pathname: string): SurfaceTrail {
  for (const group of NAV_GROUPS) {
    const item = group.items.find((i) => !i.comingSoon && under(pathname, i.to));
    if (item) return { section: group.labelKey, page: { to: item.to, labelKey: item.labelKey } };
  }
  for (const entry of NAV_BAR) {
    if (entry.kind !== "link") continue;
    const page = [entry, ...(entry.pages ?? [])].find((e) => under(pathname, e.to));
    if (page) return { section: null, page: { to: page.to, labelKey: page.labelKey } };
  }
  throw new Error(`${pathname} is no page of the navigation: a work surface's header needs one`);
}
