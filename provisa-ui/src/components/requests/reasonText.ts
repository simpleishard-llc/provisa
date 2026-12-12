// Copyright (c) 2026 Kenneth Stott
// Canary: 90eb22b1-56a8-4312-a27a-4520ce8ecbb4
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

import type { TFunction } from "i18next";

const NAMED = ["role_too_broad", "role_declined", "withdrawn"];

/** Why a request ended, as its reader reads it: the standard reasons in their language, a free
 *  one as it was written. */
export function declineReasonText(t: TFunction, reason: string | null): string | null {
  return reason !== null && NAMED.includes(reason) ? t(`accessRequests.why_${reason}`) : reason;
}
