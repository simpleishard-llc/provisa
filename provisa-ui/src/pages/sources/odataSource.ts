// Copyright (c) 2026 Kenneth Stott
// Canary: 5fbd57b9-2a69-46e9-af3c-d1c1d8dca6f7
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2192: an OData source's settings as the form holds them and as its mapping keeps them
// (provisa/odata_source/code_source.py): its auth, each table's capability settings -- the
// columns a filter is sent on, and whether the service takes $top and $skip -- and its page bound.
// The form holds them as strings beside the auth's fields: the capability settings as their JSON.

import { mappingKeysOf } from "./descriptor";

export const ODATA_SOURCE = "odata";

/** The mapping keys the OData source is saved with (the descriptor's). */
const KEY = mappingKeysOf(ODATA_SOURCE, ["auth", "capabilities", "max_pages"] as const);

/** The auth types the mapping takes (code_source.py) and the fields each sends. */
export const ODATA_AUTH_TYPES = ["none", "bearer", "basic", "header"] as const;
const AUTH_FIELDS: Record<string, string[]> = {
  none: [],
  bearer: ["token"],
  basic: ["username", "password"],
  header: ["header", "token"],
};

/** One table's capability settings, as the mapping keeps them. */
export interface ODataCapability {
  filterable: string[];
  top: boolean;
  skip: boolean;
}

/** The capability settings the form holds, by table; none before a save or a Detect. */
export function capabilitiesOf(fields: Record<string, string>): Record<string, ODataCapability> {
  const held = fields[KEY.capabilities];
  return held ? (JSON.parse(held) as Record<string, ODataCapability>) : {};
}

/** `fields` with the capability settings replaced by `capabilities`. */
export function withODataCapabilities(
  fields: Record<string, string>,
  capabilities: Record<string, ODataCapability>,
): Record<string, string> {
  return { ...fields, [KEY.capabilities]: JSON.stringify(capabilities) };
}

/** The page bound the form holds ("" when none is set: the server starts it at its default). */
export const maxPagesOf = (fields: Record<string, string>): string => fields[KEY.max_pages] ?? "";

export const withMaxPages = (fields: Record<string, string>, value: string) => ({
  ...fields,
  [KEY.max_pages]: value,
});

/** The auth the form describes, in the mapping's shape; null for none. */
export function odataAuth(
  authType: string,
  fields: Record<string, string>,
): Record<string, string> | null {
  const sent = AUTH_FIELDS[authType];
  if (sent === undefined) throw new Error(`the OData source's auth type ${authType} is unknown`);
  if (sent.length === 0) return null;
  // A field not typed in yet is sent as the empty value it shows.
  return { type: authType, ...Object.fromEntries(sent.map((f) => [f, fields[f] ?? ""])) };
}

/** The mapping the source is saved with: its auth, and the capability settings and page bound
 * the form holds (left out, the server seeds them from $metadata and its default). */
export function odataMappingJson(authType: string, fields: Record<string, string>): string {
  const auth = odataAuth(authType, fields);
  const capabilities = capabilitiesOf(fields);
  const maxPages = maxPagesOf(fields).trim();
  return JSON.stringify({
    ...(auth ? { [KEY.auth]: auth } : {}),
    ...(Object.keys(capabilities).length ? { [KEY.capabilities]: capabilities } : {}),
    ...(maxPages ? { [KEY.max_pages]: Number(maxPages) } : {}),
  });
}

/** What a saved source's mapping puts back in the form. */
export function odataSeed(mappingJson: string): {
  authType: string;
  authFields: Record<string, string>;
} {
  const mapping = JSON.parse(mappingJson) as Record<string, unknown>;
  // A source saved with no auth keeps none in its mapping.
  const auth = mapping[KEY.auth] as Record<string, string> | undefined;
  const authType = auth === undefined ? "none" : auth.type;
  const sent = AUTH_FIELDS[authType];
  if (sent === undefined) throw new Error(`the OData source's auth type ${authType} is unknown`);
  const authFields: Record<string, string> = Object.fromEntries(
    sent.map((f) => [f, (auth as Record<string, string>)[f]]),
  );
  if (mapping[KEY.capabilities] !== undefined)
    authFields[KEY.capabilities] = JSON.stringify(mapping[KEY.capabilities]);
  if (mapping[KEY.max_pages] !== undefined)
    authFields[KEY.max_pages] = String(mapping[KEY.max_pages]);
  return { authType, authFields };
}
