// Copyright (c) 2026 Kenneth Stott
// Canary: 86e419c3-4aeb-47af-b006-48f1c396a357
// Canary: placeholder
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-1923, REQ-2192 (amended 2026-11-30): SAP, a branded source carried by the OData source.
// Its form adds to the OData form only what SAP needs: the system's address, where its catalog
// service lists the services to pick from; its client, sent as sap-client; and SAP's auth --
// basic, an API key in the APIKey header, or OAuth client credentials
// (provisa/odata_source/brands.py). It is saved as an OData source whose hints name the brand.

import { fieldChoices, hintKey, mappingKeysOf } from "./descriptor";
import { odataMapping, odataSeed } from "./odataSource";

export const SAP = "sap";

const BRAND = hintKey(SAP, "brand");
const KEY = mappingKeysOf(SAP, ["system_url", "sap_client", "auth"] as const);

/** The auth types SAP takes, in the descriptor's order. */
export const SAP_AUTH_TYPES = fieldChoices(SAP, "mappingJson", KEY.auth);

/** The header an API key is sent in (SAP's Business Accelerator Hub sandbox). */
export const SAP_API_KEY_HEADER = "APIKey";

/** What an SAP source saves in its federation hints: its brand. */
export function sapHints(): Record<string, string> {
  return { [BRAND]: SAP };
}

/** The form's fields with an API key auth's header filled in: the key goes in APIKey. */
export function sapAuthFields(
  authType: string,
  fields: Record<string, string>,
): Record<string, string> {
  return authType === "header" ? { ...fields, header: SAP_API_KEY_HEADER } : fields;
}

/** The mapping an SAP source is saved with: the OData source's, its system and its client. */
export function sapMappingJson(authType: string, fields: Record<string, string>): string {
  const system = (fields[KEY.system_url] ?? "").trim();
  const client = (fields[KEY.sap_client] ?? "").trim();
  return JSON.stringify({
    ...odataMapping(authType, sapAuthFields(authType, fields)),
    ...(system ? { [KEY.system_url]: system } : {}),
    ...(client ? { [KEY.sap_client]: client } : {}),
  });
}

/** What a saved SAP source's mapping puts back in the form. */
export function sapSeed(mappingJson: string): {
  authType: string;
  authFields: Record<string, string>;
} {
  const { authType, authFields } = odataSeed(mappingJson);
  const mapping = JSON.parse(mappingJson) as Record<string, unknown>;
  for (const key of [KEY.system_url, KEY.sap_client]) {
    if (typeof mapping[key] === "string") authFields[key] = mapping[key];
  }
  return { authType, authFields };
}
