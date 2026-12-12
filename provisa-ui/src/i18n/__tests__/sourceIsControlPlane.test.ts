// Copyright (c) 2026 Kenneth Stott
// Canary: 8662e15c-29b3-4c2e-aaeb-9e4d5757270b
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// Saving a PostgreSQL source that connects to the control plane's own database with its login is
// refused with the code schema.source_is_control_plane (param source). The code must resolve to
// the reader's wording, in every locale, and take the param.

import { describe, expect, it } from "vitest";
import { i18nReady, loadCatalog, supportedLngs } from "../index";
import { serverMessage } from "../serverMessage";

const body = {
  code: "schema.source_is_control_plane",
  params: { source: "orders-pg" },
  message: "server english text",
};

const schemaOf = async (lng: string) =>
  ((await loadCatalog(lng)).serverErrors as { schema: Record<string, string> }).schema;

describe("schema.source_is_control_plane", () => {
  it("resolves to the catalog message, not the server's raw text", async () => {
    await i18nReady;
    const text = serverMessage(body, "fallback");
    expect(text).not.toBe("server english text");
    expect(text).toContain("orders-pg");
    expect(text).toContain("control plane's own database");
    expect(text).toContain("its own login");
  });

  for (const lng of supportedLngs) {
    it(`${lng}: the message exists, takes source and is translated`, async () => {
      const text = (await schemaOf(lng)).source_is_control_plane;
      expect(typeof text, lng).toBe("string");
      expect(text, lng).toContain("{{source}}");
      expect(text, lng).not.toMatch(/REQ-/);
      if (lng !== "en") expect(text, lng).not.toBe((await schemaOf("en")).source_is_control_plane);
    });
  }
});
