// Copyright (c) 2026 Kenneth Stott
// Canary: 2f03b2a3-9173-43cd-90d9-ad757d12d157
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// The lifecycle every governed object shares -- a glossary term (REQ-2144), a data product: draft,
// live (approved, for a term: REQ-1387), deprecated, retired -- drawn by the one StatusBadge
// (REQ-2277 rule 13). The object's page names each status in its own words; the tones are the
// lifecycle's.

import type { StatusTone } from "../StatusBadge";
import type { LifecycleStatus } from "../../types/lifecycle";

/** A badge's status: the lifecycle's, or a term's approved (REQ-1387), which takes live's place. */
export type LifecycleBadgeStatus = LifecycleStatus | "approved";

export const LIFECYCLE_TONE: Readonly<Record<LifecycleBadgeStatus, StatusTone>> = {
  draft: "pending",
  live: "ok",
  approved: "ok",
  deprecated: "off",
  retired: "warn",
};
