// Copyright (c) 2026 Kenneth Stott
// Canary: 515a0952-f41a-4b72-b44d-f22ae2a8f10b
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2459 (amended 2026-12-24): the confirmed sources of the entities a graph draws, read from the
// server once the graph holds an entity, and again when the glossary changes.

import { useEffect, useState } from "react";
import { fetchEntities } from "../../api/entities";
import { sourcesByEntity, type SourcesByEntity } from "./entitySources";

/** ``sources``: null until read. ``error``: why they cannot be (a reader of the glossary may have no
 * access to the entities): the graph then says so and tells no table apart. */
export function useEntitySources(enabled: boolean): {
  sources: SourcesByEntity | null;
  error: string | null;
} {
  const [sources, setSources] = useState<SourcesByEntity | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [changes, setChanges] = useState(0);
  useEffect(() => {
    const changed = () => setChanges((n) => n + 1);
    window.addEventListener("provisa:glossary-changed", changed);
    return () => window.removeEventListener("provisa:glossary-changed", changed);
  }, []);
  useEffect(() => {
    if (!enabled) return;
    let live = true;
    fetchEntities().then(
      ({ entities }) => {
        if (!live) return;
        setSources(sourcesByEntity(entities));
        setError(null);
      },
      (e: unknown) => {
        if (!live) return;
        setSources(null);
        setError(e instanceof Error ? e.message : String(e));
      },
    );
    return () => {
      live = false;
    };
  }, [enabled, changes]);
  return { sources, error };
}
