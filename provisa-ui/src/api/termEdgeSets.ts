// Copyright (c) 2026 Kenneth Stott
// Canary: 23c0c347-8592-4b03-80e8-eede296ffe51
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2281 (amended 2026-12-03, BULK ACCEPT): accepting the suggested term edge of many uncovered
// table relationships at once -- previewed first, made as one change set, undone in one action.

import { requestFailed, serverMessage } from "../i18n/serverMessage";

const API_BASE = import.meta.env.VITE_API_BASE || "";

/** One mapping a bulk accept makes: the term edge, the table relationships it covers, and why the
 * viewer may not make it (null: it may). */
export interface TermEdgeMapping {
  from_term_id: number;
  from_name: string;
  to_term_id: number;
  to_name: string;
  rel_type: string;
  relationships: string[];
  refused: string | null;
}

export interface TermEdgePreview {
  mappings: TermEdgeMapping[];
  /** The relationships asked about that suggest no term edge. */
  without_suggestion: string[];
}

/** The latest bulk accept that can be undone. */
export interface TermEdgeChangeSet {
  id: number;
  made_by: string | null;
  made_at: string;
  mappings: unknown[];
}

async function ask<T>(op: string, path: string, body?: unknown): Promise<T> {
  const resp = await fetch(
    `${API_BASE}/admin/glossary/edge-sets${path}`,
    body === undefined
      ? undefined
      : {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify(body),
        },
  );
  if (!resp.ok) {
    const refused = await resp.json().catch(() => ({ detail: resp.statusText }));
    throw new Error(serverMessage(refused, requestFailed(op, resp.status)));
  }
  return resp.json() as Promise<T>;
}

export const previewTermEdges = (relationships: string[]) =>
  ask<TermEdgePreview>("previewTermEdges", "/preview", { relationships });

/** Make exactly ``mappings``, as previewed: refused when the model has since changed. */
export const acceptTermEdges = (mappings: TermEdgeMapping[]) =>
  ask<{ id: number; accepted: number }>("acceptTermEdges", "", {
    relationships: mappings.flatMap((m) => m.relationships),
    edges: mappings.map(({ from_term_id, to_term_id, rel_type }) => ({
      from_term_id,
      to_term_id,
      rel_type,
    })),
  });

export const fetchLatestTermEdgeSet = () =>
  ask<{ change_set: TermEdgeChangeSet | null }>("fetchLatestTermEdgeSet", "/latest");

export const undoTermEdgeSet = (id: number) =>
  ask<{ id: number; restored: number }>("undoTermEdgeSet", `/${id}/undo`, {});
