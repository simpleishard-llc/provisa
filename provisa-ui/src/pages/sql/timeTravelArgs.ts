// Copyright (c) 2026 Kenneth Stott
// Canary: 9c4e2a71-5b3d-4f6e-8a1c-7d2b0e9f3c58
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-1163 (amended 2026-10-25): time travel is an argument of the relation that has versions,
// written where the statement names it -- "banking"."view_eod_totals"(as_recorded => '…'). The SQL
// explorer's "as of" and "as recorded" pickers write those arguments into the statement: on each
// relation that travels in time, the ones it takes: a bitemporal one both, an Iceberg or Delta
// table as_recorded alone (its snapshots), an ontology table as_of alone (the model's commits,
// REQ-2401). The text stays the one statement that runs; the pickers only edit it.

import { tableSqlRef, type SqlNamedTable } from "../../naming";
import type { RegisteredTable } from "../../types/admin";

export interface TimeTravelRelation extends SqlNamedTable {
  timeTravel: RegisteredTable["timeTravel"];
}

type TimeTravelKind = NonNullable<TimeTravelRelation["timeTravel"]>;

/** Which of the two times: what a relation takes, or the pickers a statement is offered. */
export interface TimesTaken {
  asOf: boolean;
  asRecorded: boolean;
}

const TAKES: Record<TimeTravelKind, TimesTaken> = {
  bitemporal: { asOf: true, asRecorded: true },
  snapshot: { asOf: false, asRecorded: true },
  history: { asOf: true, asRecorded: false },
};

export interface TimeTravelPick {
  asOf: string | null;
  asRecorded: string | null;
}

function escapeRegExp(text: string): string {
  return text.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
}

/** The argument list a relation of ``kind`` is read with under ``pick``; "" when none applies. */
function argumentsFor(kind: TimeTravelKind, pick: TimeTravelPick): string {
  const said: string[] = [];
  if (TAKES[kind].asOf && pick.asOf) said.push(`as_of => '${pick.asOf}'`);
  if (TAKES[kind].asRecorded && pick.asRecorded) said.push(`as_recorded => '${pick.asRecorded}'`);
  return said.length > 0 ? `(${said.join(", ")})` : "";
}

/**
 * ``sql`` with every reference to a relation of ``relations`` that travels in time read at
 * ``pick``: its arguments written after its name, replacing any it had; none when the pick says
 * nothing for it. A relation that keeps no versions is left as it is.
 */
export function withTimeTravel(
  sql: string,
  relations: readonly TimeTravelRelation[],
  pick: TimeTravelPick,
): string {
  let out = sql;
  for (const relation of relations) {
    if (relation.timeTravel === null) continue;
    const ref = escapeRegExp(tableSqlRef(relation));
    // The reference, then any argument list it already carries (a time-travel call's arguments
    // are quoted times, so they hold no parenthesis).
    const reference = new RegExp(`${ref}(\\s*\\([^()]*\\))?`, "g");
    out = out.replace(
      reference,
      `${tableSqlRef(relation)}${argumentsFor(relation.timeTravel, pick)}`,
    );
  }
  return out;
}

/**
 * The pickers offered over ``sql``: the times the relations it names take, together. Both while it
 * names none that travels in time, as over an empty editor.
 */
export function timesOffered(sql: string, relations: readonly TimeTravelRelation[]): TimesTaken {
  const taken = relations.flatMap((relation) =>
    relation.timeTravel !== null && sql.includes(tableSqlRef(relation))
      ? [TAKES[relation.timeTravel]]
      : [],
  );
  if (taken.length === 0) return { asOf: true, asRecorded: true };
  return {
    asOf: taken.some((times) => times.asOf),
    asRecorded: taken.some((times) => times.asRecorded),
  };
}
