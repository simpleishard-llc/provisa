// Copyright (c) 2026 Kenneth Stott
// Canary: 01457cbf-9546-46f1-824b-0c81a8d35f2f
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

import { useEffect, useState } from "react";
import { fetchActions } from "../api/actions";

/** The names of the commands that declare the freshness contract (REQ-858), in order: the ones a
 *  table's freshness may be asked of. Null while they are read. */
export function useFreshnessCommands(): { commands: string[] | null; error: string | null } {
  const [commands, setCommands] = useState<string[] | null>(null);
  const [error, setError] = useState<string | null>(null);
  useEffect(() => {
    let live = true;
    fetchActions().then(
      ({ functions, webhooks }) => {
        if (!live) return;
        const declaring = [...functions, ...webhooks].filter((c) => c.freshnessContract != null);
        setCommands(declaring.map((c) => c.name).sort((a, b) => a.localeCompare(b)));
      },
      (e: Error) => live && setError(e.message),
    );
    return () => {
      live = false;
    };
  }, []);
  return { commands, error };
}
