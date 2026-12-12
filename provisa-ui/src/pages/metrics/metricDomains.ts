// Copyright (c) 2026 Kenneth Stott
// Canary: 9993213c-1e8b-423f-bcde-400cbd049059
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-1319 (amended 2026-12-04): a metric's domains are derived from what it reads; editing it
// needs the edit right in every one of them, as the server gates the save and the delete
// (api/admin/domain_guard.py metric_domains, require_domains).

import type { Metric } from "../../types/admin";

/** The domains the navbar's Domains filter shows the metric under: its own, or none for a public
 * one, which is listed in every domain (REQ-2319) as an item of no domain is. */
export function listingDomains(m: Pick<Metric, "domains" | "public">): readonly string[] {
  return m.public ? [] : m.domains;
}

/** The metric's domains the user does not reach (``domainAccess``: the domains the acting roles
 * reach, ``*`` for every one): none means the user may edit it. */
export function domainsOutOfReach(
  domainAccess: readonly string[],
  domains: readonly string[],
): string[] {
  if (domainAccess.includes("*")) return [];
  return domains.filter((d) => !domainAccess.includes(d));
}
