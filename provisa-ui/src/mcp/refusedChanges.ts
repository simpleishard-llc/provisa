// Copyright (c) 2026 Kenneth Stott
// Canary: 2f8e0f62-b03a-4207-b9b9-21997cf21a11
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2114 (amended 2026-12-31): the changes Polly proposed that the server refused, so that the
// same one is not put to the person again and the one that puts it right says why.

import { Kind, parse, valueFromASTUntyped } from "graphql";

/** One change a proposal makes: what it changes with, and that with its arguments. */
export interface Change {
  /** A mutation's name, or a route's method and path. */
  kind: string;
  /** The same for the same arguments, however they are written or ordered. */
  key: string;
  /** Where a mutation's answer holds this change's. */
  answeredAs: string;
}

/** `value` with the names of every object in one order. */
function inOrder(value: unknown): unknown {
  if (Array.isArray(value)) return value.map(inOrder);
  if (value === null || typeof value !== "object") return value;
  return Object.fromEntries(
    Object.entries(value)
      .sort(([a], [b]) => (a < b ? -1 : a > b ? 1 : 0))
      .map(([name, held]) => [name, inOrder(held)]),
  );
}

const change = (kind: string, given: unknown, answeredAs = kind): Change => ({
  kind,
  key: `${kind} ${JSON.stringify(inOrder(given))}`,
  answeredAs,
});

/** The changes `mutation` makes: each mutation it calls, with the arguments it is given. */
export function mutationChanges(mutation: string, variables: Record<string, unknown>): Change[] {
  return parse(mutation).definitions.flatMap((definition) =>
    definition.kind !== Kind.OPERATION_DEFINITION
      ? []
      : definition.selectionSet.selections.flatMap((called) =>
          called.kind !== Kind.FIELD
            ? []
            : [
                change(
                  called.name.value,
                  Object.fromEntries(
                    (called.arguments ?? []).map((given) => [
                      given.name.value,
                      valueFromASTUntyped(given.value, variables),
                    ]),
                  ),
                  (called.alias ?? called.name).value,
                ),
              ],
        ),
  );
}

/** The change a request to a REST route makes. */
export const requestChange = (method: string, path: string, given: unknown): Change =>
  change(`${method} ${path}`, given);

/** Why one mutation's answer refuses its change; null when it does not. An answer of several
 *  (createRelationships, a bulk delete) refuses when any of them does. */
export function refusalIn(answer: unknown): string | null {
  if (Array.isArray(answer)) {
    const reasons = answer.map(refusalIn).filter((reason) => reason !== null);
    return reasons.length === 0 ? null : reasons.join(" ");
  }
  if (answer === null || typeof answer !== "object") return null;
  const said = answer as Record<string, unknown>;
  if (said.success === false) {
    const stated = said.message ?? said.code;
    return stated === undefined || stated === null
      ? "The change was refused, and it did not ask for the reason (select message and code)."
      : String(stated);
  }
  if (Array.isArray(said.refused) && said.refused.length > 0) {
    return (said.refused as { name?: unknown; reason?: unknown }[])
      .map((one) => `${String(one.name)}: ${String(one.reason)}`)
      .join(" ");
  }
  return "result" in said ? refusalIn(said.result) : null;
}

/** Whether `answer` is a change's outcome that does not say what the outcome was. */
export const outcomeUnasked = (answer: unknown): boolean =>
  answer !== null &&
  typeof answer === "object" &&
  "__typename" in answer &&
  answer.__typename === "MutationResult" &&
  !("success" in answer);

/** The changes refused since the person's last question. */
export class RefusedChanges {
  /** Why each was refused, by its key: not proposed again as it was. */
  private held = new Map<string, string>();
  /** Those a corrected change has not followed yet, the oldest first. */
  private open: { kind: string; reason: string }[] = [];

  /** The person asked again: what was refused before may be allowed now. */
  asked(): void {
    this.held.clear();
    this.open = [];
  }

  /** Why one of `changes`, proposed as it was refused, was refused; null when none was. */
  repeated(changes: Change[]): string | null {
    for (const { key } of changes) {
      const reason = this.held.get(key);
      if (reason !== undefined) return reason;
    }
    return null;
  }

  /** Why the change that `changes` puts right was refused, said once; undefined for none. */
  correcting(changes: Change[]): string | undefined {
    const at = this.open.findIndex(({ kind }) => changes.some((c) => c.kind === kind));
    return at === -1 ? undefined : this.open.splice(at, 1)[0].reason;
  }

  /** What became of `changes`: why each was refused, or null for one that was made. */
  answered(changes: Change[], refusals: (string | null)[]): void {
    // One that was made may be what another needed (its table, now registered).
    if (refusals.some((reason) => reason === null)) this.held.clear();
    changes.forEach(({ kind, key }, i) => {
      const reason = refusals[i];
      if (reason === null) return;
      this.held.set(key, reason);
      this.open.push({ kind, reason });
    });
  }
}
