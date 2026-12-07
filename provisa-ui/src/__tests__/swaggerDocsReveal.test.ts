// Copyright (c) 2026 Kenneth Stott
// Canary: 02b65eb9-f3f8-491a-9dc1-962141a10bce
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

/**
 * The REST docs start with every tag collapsed (openapi_spec.py: docExpansion "none"): with every
 * tag open, Swagger UI rendered a handful of a large model's operations and no more, and a handed
 * call (NL "Open in OpenAPI") waited for an operation that was never drawn. The page opens the tag
 * that holds the operation, which renders it.
 */

import { describe, it, expect } from "vitest";
import { revealOperation } from "../pages/openapi/swaggerDocs";

const waitFor = async (predicate: () => boolean) => predicate();

/** A Swagger UI tag: its header, and its operations once it is opened (as Swagger renders them). */
function tag(doc: Document, name: string, paths: string[]) {
  const section = doc.createElement("div");
  section.className = "opblock-tag-section";
  const header = doc.createElement("h3");
  header.className = "opblock-tag";
  header.setAttribute("data-tag", name);
  header.setAttribute("data-is-open", "false");
  const body = doc.createElement("div");
  header.addEventListener("click", () => {
    const open = header.getAttribute("data-is-open") !== "true";
    header.setAttribute("data-is-open", String(open));
    body.innerHTML = open
      ? paths
          .map(
            (p) => `<div class="opblock"><span class="opblock-summary-method">GET</span>
              <span data-path="${p}"></span></div>`,
          )
          .join("")
      : "";
  });
  section.append(header, body);
  doc.body.append(section);
  return header;
}

describe("revealOperation", () => {
  it("opens the tag the path names and finds the operation it renders", async () => {
    document.body.innerHTML = "";
    const meta = tag(document, "meta", ["/meta/roles"]);
    const shelter = tag(document, "shelter", ["/shelter/assignments", "/shelter/employees"]);

    const block = await revealOperation(document, "get", "/data/rest/shelter/assignments", waitFor);

    expect(block?.querySelector("[data-path]")?.getAttribute("data-path")).toBe(
      "/shelter/assignments",
    );
    expect(shelter.getAttribute("data-is-open")).toBe("true");
    // Only the tag that holds it is opened.
    expect(meta.getAttribute("data-is-open")).toBe("false");
  });

  it("tries the other tags, closing each that does not hold it", async () => {
    document.body.innerHTML = "";
    const meta = tag(document, "meta", ["/meta/roles"]);
    const commands = tag(document, "commands", ["/commands/refresh"]);

    const block = await revealOperation(document, "get", "/data/rest/commands/refresh", waitFor);
    expect(block).toBeDefined();
    expect(commands.getAttribute("data-is-open")).toBe("true");

    const missing = await revealOperation(document, "get", "/data/rest/nowhere/x", waitFor);
    expect(missing).toBeUndefined();
    expect(meta.getAttribute("data-is-open")).toBe("false");
  });
});
