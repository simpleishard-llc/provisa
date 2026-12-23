// Copyright (c) 2026 Kenneth Stott
// Canary: e1b8a6f4-5c02-4d97-b3e8-7a49d6120cf5
//
// This source code is licensed under the Business Source License 1.1

import { useCallback, useEffect, useState } from "react";
import { fetchHeldLogs, type HeldLogOffer, type HeldLogStatus } from "./heldLog";

interface Held {
  status?: HeldLogStatus;
  offer?: HeldLogOffer;
  error?: string;
}

/** How the log `sourceId` holds stands, and the one it is offered (REQ-2451); nothing for a source
 *  being created, or while it is asked. `again` asks once more. */
export function useHeldLogs(sourceId: string | null): Held & { again: () => void } {
  const [asked, setAsked] = useState(0);
  const [held, setHeld] = useState<(Held & { of: string }) | null>(null);
  useEffect(() => {
    if (sourceId === null) return;
    let live = true;
    fetchHeldLogs(sourceId).then(
      (found) => live && setHeld({ of: sourceId, status: found.logs[0], offer: found.offers[0] }),
      (failed: Error) => live && setHeld({ of: sourceId, error: failed.message }),
    );
    return () => {
      live = false;
    };
  }, [sourceId, asked]);
  const again = useCallback(() => setAsked((n) => n + 1), []);
  return { ...(held !== null && held.of === sourceId ? held : {}), again };
}
