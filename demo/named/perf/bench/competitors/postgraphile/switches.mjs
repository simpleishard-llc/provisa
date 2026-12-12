// Copyright (c) 2026 Kenneth Stott
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.
//
// The bench's switches (REQ-2403, configurations.py), each an environment variable that is "on" or
// "off". Unset is off: every stack that does not compare configurations serves the plain product,
// and a switch that is off adds nothing to a request.
export function switchOn(name) {
  const value = process.env[name] ?? "off";
  if (value !== "on" && value !== "off") {
    throw new Error(`${name} is "${value}": expected "on" or "off"`);
  }
  return value === "on";
}

// The restricted role of the governance run and the header that names a request's role.
export const RESTRICTED_ROLE = "card_analyst";

/** A request's role from its x-role header: the restricted one, or null (unrestricted) without it. */
export function roleOf(header) {
  if (header === undefined) return null;
  if (header !== RESTRICTED_ROLE) throw new Error(`unknown x-role "${header}"`);
  return header;
}

/** One statement in the query log: a JSON line on stdout, as Hasura's query-log lines are. */
export function logQuery(entry) {
  console.log(JSON.stringify({ type: "query-log", timestamp: new Date().toISOString(), ...entry }));
}
