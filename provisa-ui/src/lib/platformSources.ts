// Copyright (c) 2026 Kenneth Stott
// Canary: e08aa873-a94c-4ca9-9af1-2ef81a81c869
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

/** The sources Provisa registers for its own tables: the control plane's and its telemetry's. Their
 * tables are read like any other, and changed by nobody: a page lists none among a person's own. */
const PLATFORM_SOURCE_IDS: readonly string[] = ["provisa-admin", "provisa-otel"];

export function isPlatformSource(sourceId: string): boolean {
  return PLATFORM_SOURCE_IDS.includes(sourceId);
}
