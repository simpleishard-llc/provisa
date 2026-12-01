// Copyright (c) 2026 Kenneth Stott
// Canary: 3d8f2b61-94c7-4e0a-b5d3-71e9c4a6f218
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-1923: when Wikidata's query service rate-limits a class table's queries past the request's
// timeout, the server refuses with 429 and wikidata.rate_limited. The table form says Wikidata is
// rate-limiting and when to retry, in the reader's language, never that it could not be reached.

import i18n from "i18next";
import { afterEach, describe, expect, it, vi } from "vitest";
import { buildWikidataClassTable } from "../wikidata";
import en from "../../i18n/locales/en/serverErrors.json";

function refuse(status: number, body: unknown) {
  vi.stubGlobal(
    "fetch",
    vi.fn().mockResolvedValue(
      new Response(JSON.stringify(body), {
        status,
        headers: { "Content-Type": "application/json" },
      }),
    ),
  );
}

const BODY = { class_id: "Q515", properties: [], filter: null, language: "en" };

afterEach(() => {
  vi.unstubAllGlobals();
});

describe("Wikidata rate limiting", () => {
  it("says Wikidata is rate-limiting and when to retry", async () => {
    await i18n.init({ lng: "en", resources: { en: { translation: en } } });
    refuse(429, {
      // The server's own words differ, so only the catalog's wording passes.
      detail: "(server wording)",
      code: "wikidata.rate_limited",
      params: { seconds: 120 },
    });
    await expect(buildWikidataClassTable(BODY)).rejects.toThrow(
      "Wikidata is rate-limiting requests: retry in 120 seconds",
    );
  });

  it("says Wikidata is rate-limiting when it named no wait", async () => {
    await i18n.init({ lng: "en", resources: { en: { translation: en } } });
    refuse(429, {
      detail: "(server wording)",
      code: "wikidata.rate_limited_unstated",
      params: {},
    });
    const refused = buildWikidataClassTable(BODY);
    await expect(refused).rejects.toThrow(/rate-limiting/);
    await expect(refused).rejects.not.toThrow(/could not be reached/);
  });
});
