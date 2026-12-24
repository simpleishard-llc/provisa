// Copyright (c) 2026 Kenneth Stott
// Canary: b86e13d4-07a5-4c9f-8d21-f4e90a7c5b36
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

import { useCallback, useEffect, useState } from "react";
import { fetchHubGraph, type HubGraph } from "../../api/entityInstances";
import { fetchEntityRecord, type EntityRecord } from "../../api/entityRecord";

const messageOf = (e: unknown): string => (e instanceof Error ? e.message : String(e));

export interface OpenRecord {
  /** null while it is read, and where it cannot be. */
  record: EntityRecord | null;
  problem: string | null;
  /** Reads it again (a domain has just adopted its entity). */
  reload: () => Promise<void>;
}

/** The record the address names, as the reader may read it; none while ``key`` is null. */
export function useEntityRecord(entity: string | null, key: string | null): OpenRecord {
  const [read, setRead] = useState<{
    entity: string;
    key: string;
    record: EntityRecord | null;
    problem: string | null;
  } | null>(null);
  const load = useCallback(
    (live: () => boolean) => {
      if (entity === null || key === null) return Promise.resolve();
      return fetchEntityRecord(entity, key).then(
        (record) => {
          if (live()) setRead({ entity, key, record, problem: null });
        },
        (e: unknown) => {
          if (live()) setRead({ entity, key, record: null, problem: messageOf(e) });
        },
      );
    },
    [entity, key],
  );
  useEffect(() => {
    let live = true;
    void load(() => live);
    return () => {
      live = false;
    };
  }, [load]);
  // What was read last is shown only while it is the record the address names.
  const shown = read !== null && read.entity === entity && read.key === key ? read : null;
  const reload = useCallback(() => load(() => true), [load]);
  return { record: shown?.record ?? null, problem: shown?.problem ?? null, reload };
}

/** The entity graph as the reader's rights serve it, read once. */
export function useHubGraph(): { graph: HubGraph | null; problem: string | null } {
  const [graph, setGraph] = useState<HubGraph | null>(null);
  const [problem, setProblem] = useState<string | null>(null);
  useEffect(() => {
    let live = true;
    fetchHubGraph().then(
      (read) => {
        if (live) setGraph(read);
      },
      (e: unknown) => {
        if (live) setProblem(messageOf(e));
      },
    );
    return () => {
      live = false;
    };
  }, []);
  return { graph, problem };
}
