// Copyright (c) 2026 Kenneth Stott
// Canary: caf60d25-8894-4248-8ecf-cdbea5dd5485
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2141: the links a term's Unlinked tables finding opens the Relationships page by. A
// relationship's link (REQ-2241) with `edit` opens its detail in edit, to mark it the same entity;
// a same-entity link (sameEntityAddHref) opens + Relationship filled to declare two tables so. Each
// acts once: the page takes the parameters off the URL as it does what they say.

import { useEffect, useLayoutEffect, useRef } from "react";
import { useSearchParams } from "react-router-dom";
import type { ListedTable, Relationship } from "../../types/admin";
import { SAME_ENTITY_ADD_PARAMS, sameEntityFormOf, type RelForm } from "./relationship-types";

export function useRelationshipLinkActions({
  ready,
  tables,
  relationships,
  openId,
  openAdd,
  startEdit,
}: {
  /** The page's relationships and tables are read. */
  ready: boolean;
  tables: ListedTable[];
  relationships: Relationship[];
  /** The relationship whose detail is open. */
  openId: string | null;
  /** Open + Relationship with this form. */
  openAdd: (form: RelForm) => void;
  /** Open this relationship's detail in edit. */
  startEdit: (rel: Relationship) => void;
}): void {
  const [searchParams, setSearchParams] = useSearchParams();
  // The page's values as of its last render: the effect acts on the URL, not on each new render.
  const latest = useRef({ tables, relationships, openId, openAdd, startEdit });
  useLayoutEffect(() => {
    latest.current = { tables, relationships, openId, openAdd, startEdit };
  });
  // The URL acted on last, so each link acts once.
  const handled = useRef<string | null>(null);
  useEffect(() => {
    if (!ready) return;
    const key = searchParams.toString();
    if (handled.current === key) return;
    handled.current = key;
    const now = latest.current;
    const form = sameEntityFormOf(searchParams, now.tables);
    const edit = searchParams.has("edit");
    if (form === null && !edit) return;
    if (form !== null) now.openAdd(form);
    const rel = edit ? now.relationships.find((r) => String(r.id) === now.openId) : undefined;
    if (rel) now.startEdit(rel);
    setSearchParams(
      (p) => {
        const n = new URLSearchParams(p);
        for (const k of [...SAME_ENTITY_ADD_PARAMS, "edit"]) n.delete(k);
        return n;
      },
      { replace: true },
    );
  }, [ready, searchParams, setSearchParams]);
}
