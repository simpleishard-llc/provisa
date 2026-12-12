// Copyright (c) 2026 Kenneth Stott
// Canary: c8fa7461-d01c-46ea-9691-594285bf7c31
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2299: how an environment's status reads wherever it is shown -- absent, present and inert, or
// ready -- in one wording and one colour.

import type { TFunction } from "i18next";
import type { Environment, EnvironmentStatus } from "../api/environments";

export const ENVIRONMENT_STATUS_COLOR: Record<EnvironmentStatus, string> = {
  absent: "gray",
  inert: "yellow",
  ready: "green",
};

/** The status in words; a ready environment with unbound sources says how many. */
export function environmentStatusLabel(t: TFunction, e: Environment): string {
  return e.status === "ready" && e.unbound_source_count > 0
    ? t("environmentStatus.readyUnbound", { unbound: e.unbound_source_count })
    : t(`environmentStatus.${e.status}`);
}
