// Copyright (c) 2026 Kenneth Stott
// Canary: 03c5a85e-46e1-49a5-a2ca-b0ceed9c235e
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// What the server says of a source kind before anything is saved (/admin/source-kinds/{kind}).
// Each fact is a rule the server owns; the form asks rather than keep its own list of kinds:
// - cache_ttl_required: a source of the kind must state its Cache TTL itself -- every table of
//   it lands and refreshes by that one clock (REQ-1907);
// - sentinel_path: a source of the kind can have a sentinel marker (REQ-1148);
// - tables_land: every table of a source of the kind is served from a replica under the engine
//   bound here, so one registered under a ttl signal needs a Cache TTL, its own or its source's;
//   For a code source this depends on the source itself, not only its kind (its mode, dev or
//   built, and the engine's attach rule), so the Register Table form asks per source
//   (/admin/source-kinds/{kind}/sources/{id}, REQ-2267);
// - live_only: its tables are read live, never replicated, so no replication setting is offered.
// - reach, push_cadence (REQ-2492): a PUSH kind is offered no replica or freshness setting; its
//   cadence, where it has one, is shown in their place.

import { useEffect, useState } from "react";
import type { SourceTypeReach } from "../../api/admin";

export interface SourceKind {
  cache_ttl_required: boolean;
  sentinel_path: boolean;
  tables_land: boolean;
  live_only: boolean;
  /** REQ-2492: the kind's reach on the bound engine, absent where the engine does not reach it. */
  reach?: SourceTypeReach;
  /** REQ-2492: the setting that is a pushed kind's cadence ("cache_ttl"), or null. */
  push_cadence: "cache_ttl" | null;
}

const asked = new Map<string, Promise<SourceKind>>();
const askedSource = new Map<string, Promise<boolean>>();

/** Forget what was asked, so each kind is asked again (its facts follow the engine the server is
 * bound to, which a running deployment may change). */
export function forgetSourceKinds(): void {
  asked.clear();
  askedSource.clear();
}

/** The kind's facts, asked of the server once per kind. */
export function sourceKind(kind: string): Promise<SourceKind> {
  let answer = asked.get(kind);
  if (!answer) {
    answer = fetch(`/admin/source-kinds/${encodeURIComponent(kind)}`).then(async (reply) => {
      if (!reply.ok) throw new Error(`source kind ${kind}: ${reply.status}`);
      return (await reply.json()) as SourceKind;
    });
    // A failed ask is asked again next time, not remembered.
    answer.catch(() => asked.delete(kind));
    asked.set(kind, answer);
  }
  return answer;
}

/** Whether the tables of source `sourceId` (of `kind`) are served from a replica under the bound
 * engine, asked of the server once per source. */
export function sourceTablesLand(kind: string, sourceId: string): Promise<boolean> {
  const key = `${kind}/${sourceId}`;
  let answer = askedSource.get(key);
  if (!answer) {
    answer = fetch(
      `/admin/source-kinds/${encodeURIComponent(kind)}/sources/${encodeURIComponent(sourceId)}`,
    ).then(async (reply) => {
      if (!reply.ok) throw new Error(`source ${sourceId}: ${reply.status}`);
      return ((await reply.json()) as { tables_land: boolean }).tables_land;
    });
    answer.catch(() => askedSource.delete(key));
    askedSource.set(key, answer);
  }
  return answer;
}

/** Whether the tables of the chosen source land, or null until the server has said (and when it
 * could not be asked: the server states the rule again when the table is saved). */
export function useSourceTablesLand(kind: string, sourceId: string): boolean | null {
  const [known, setKnown] = useState<{ key: string; said: boolean } | null>(null);
  const key = `${kind}/${sourceId}`;
  useEffect(() => {
    if (!kind || !sourceId) return;
    let current = true;
    sourceTablesLand(kind, sourceId).then(
      (said) => current && setKnown({ key, said }),
      () => undefined,
    );
    return () => {
      current = false;
    };
  }, [kind, sourceId, key]);
  return known !== null && known.key === key ? known.said : null;
}

/** The kind's facts, or null until the server has said them (and when it could not be asked:
 * the server states each rule again when the source is saved). */
export function useSourceKind(kind: string): SourceKind | null {
  const [known, setKnown] = useState<{ kind: string; said: SourceKind } | null>(null);
  useEffect(() => {
    if (!kind) return;
    let current = true;
    sourceKind(kind).then(
      (said) => current && setKnown({ kind, said }),
      () => undefined,
    );
    return () => {
      current = false;
    };
  }, [kind]);
  return known !== null && known.kind === kind ? known.said : null;
}

/** Whether a source of `kind` must state its Cache TTL. False until the server has said so: the
 * server refuses the save by name either way (schema.source_cache_ttl_required). */
export function useCacheTtlRequired(kind: string): boolean {
  return useSourceKind(kind)?.cache_ttl_required === true;
}
