// Copyright (c) 2026 Kenneth Stott
// Canary: 4b8e2f61-d07a-4c39-9e15-a6c3f0d82b97
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2434: the follow-up suggestions for Polly's last answer, chosen from what that answer
// produced. A result offers Chart this, Apply to all the data (when rows were left out) and Save as
// view (where the reader may create one); a query she wrote offers Run it and Explain it; an error
// offers Fix it. At most three, and never an action the reader's role cannot take.

import type { ToolEvent } from "../hooks/useMcpChat";

/** A follow-up's key under chatPanel.followUp in the i18n catalogs; its text is what it fills. */
export type FollowUp = "chart" | "applyAll" | "saveView" | "run" | "explain" | "fix";

/** The calls of Polly's whose answer is rows: the last of them in an answer is its result. */
const DATA_CALLS = new Set(["run_sql", "call_command"]);

/** How the server names a helper's calls (polly_helpers, REQ-2470): a part of the work, not the
 *  answer's result. */
const HELPER_CALL = "helper-";

/** A query she wrote in her answer: a fenced block in one of the query languages Provisa runs. */
const WRITTEN_QUERY = /```[ \t]*(sql|cypher|graphql|sparql)\b/i;

export const MAX_FOLLOW_UPS = 3;

export function followUps({
  tools,
  answer,
  canCreateView,
}: {
  /** The calls the last answer made, in the order they began. */
  tools: ToolEvent[];
  /** The text of the last answer: every message of hers since the reader's last. */
  answer: string;
  /** The reader's role may create a view (the create_view right). */
  canCreateView: boolean;
}): FollowUp[] {
  // The last data call decides: a failed one she corrected is a result, not an error. A call the
  // browser ran (one the reader declined comes back as an error) is no data call of hers, nor is
  // a helper's.
  const data = tools.filter(
    (t) => !t.client && !t.running && !t.id.startsWith(HELPER_CALL) && DATA_CALLS.has(t.name),
  );
  const last = data[data.length - 1];
  if (last?.error) return ["fix"];
  if (last) {
    const offered: FollowUp[] = ["chart"];
    if (last.rows?.truncated || last.rows?.sampled === true) offered.push("applyAll");
    // A command's result has no statement to save; run_sql's has.
    if (last.name === "run_sql" && canCreateView) offered.push("saveView");
    return offered.slice(0, MAX_FOLLOW_UPS);
  }
  if (WRITTEN_QUERY.test(answer)) return ["run", "explain"];
  return [];
}

/** The attribute each chip carries, by which the input moves the focus onto the row. */
export const FOLLOW_UP_ATTR = "data-follow-up";

/** The row's chips, in order. */
export function followUpChips(row: HTMLElement | null): HTMLButtonElement[] {
  return row ? Array.from(row.querySelectorAll<HTMLButtonElement>(`[${FOLLOW_UP_ATTR}]`)) : [];
}
