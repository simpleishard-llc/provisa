// Copyright (c) 2026 Kenneth Stott
// Canary: 5cb1342b-e911-43fd-8467-8eb944a0ae52
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2459: what each table is to the entities, as the server resolves the groundings: read only
// where the ERD needs it, and again when the glossary changes, as the entity follows its term.

import { useEffect, useState } from "react";
import { fetchEntityTables, type EntityTables } from "../../api/entities";

export function useEntityTables(needed: boolean): {
  /** Null until read. */
  entities: EntityTables | null;
  error: string | null;
} {
  const [entities, setEntities] = useState<EntityTables | null>(null);
  const [error, setError] = useState<string | null>(null);
  useEffect(() => {
    if (!needed) return;
    let live = true;
    const read = () =>
      void fetchEntityTables().then(
        (answer) => {
          if (!live) return;
          setEntities(answer);
          setError(null);
        },
        (e: Error) => {
          if (live) setError(e.message);
        },
      );
    read();
    window.addEventListener("provisa:glossary-changed", read);
    return () => {
      live = false;
      window.removeEventListener("provisa:glossary-changed", read);
    };
  }, [needed]);
  return { entities, error };
}
