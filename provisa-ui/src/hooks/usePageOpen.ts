// Copyright (c) 2026 Kenneth Stott
// Canary: 92bbcda9-efd9-4f2a-b676-197f9f0e4a8a
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

import { useAuth } from "../context/AuthContext";
import { pageRequirement } from "../components/navGroups";
import { isDemonstrated, meetsRequirement } from "../lib/capabilities";

/** REQ-2469: whether the signed-in person's rights open the app's page at a path, read from the
 * navigation's own entry for it, as its route is gated. A page no entry names is not refused here:
 * its own route decides. A demonstrated page (REQ-1602) is opened to be shown. */
export function usePageOpen(): (path: string) => boolean {
  const { capabilities, demonstrated } = useAuth();
  return (path) => {
    const asks = pageRequirement(path);
    return (
      asks === undefined ||
      meetsRequirement(capabilities, asks) ||
      isDemonstrated(demonstrated, asks)
    );
  };
}
