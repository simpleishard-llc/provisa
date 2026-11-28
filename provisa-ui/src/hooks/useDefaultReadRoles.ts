// Copyright (c) 2026 Kenneth Stott
// Canary: c3476c3c-ca1f-4f98-a77c-a4748d9ae12d
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2365: the org's default read roles, the roles a new column's list starts with beside the
// registering role. A role list cell compares a list with them: a list equal to them shows nothing.

import { useEffect, useState } from "react";
import { fetchSettings } from "../api/admin";

/** One read shared by every cell on the page; dropped when the setting is saved. */
let shared: Promise<readonly string[]> | null = null;

/** Drop the shared read, so the next cell reads the setting as saved. */
export function forgetDefaultReadRoles(): void {
  shared = null;
}

function read(): Promise<readonly string[]> {
  if (shared === null) {
    const inflight = fetchSettings().then((s) => s.columns.default_read_roles);
    shared = inflight;
    // A failed read is not kept: the next cell asks again.
    inflight.catch(() => {
      if (shared === inflight) shared = null;
    });
  }
  return shared;
}

/** The org's default read roles; null until they are read. A failed read is thrown to the
 *  nearest error boundary, never taken for an empty list. */
export function useDefaultReadRoles(): readonly string[] | null {
  const [roles, setRoles] = useState<readonly string[] | null>(null);
  const [failure, setFailure] = useState<unknown>(null);
  useEffect(() => {
    let live = true;
    read().then(
      (r) => live && setRoles(r),
      (e: unknown) => live && setFailure(() => e),
    );
    return () => {
      live = false;
    };
  }, []);
  if (failure !== null) throw failure;
  return roles;
}
