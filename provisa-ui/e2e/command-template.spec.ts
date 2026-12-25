// Copyright (c) 2026 Kenneth Stott
// Canary: 5d2c7be4-0f91-46a8-b3d6-e87f1a9c4032
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2466: a command's template shows what the command returned and nothing else. Asked in the
// chat, change_map's result is drawn in its template from the rows; the same template also calls
// an outside address in every way a page has, and none of those calls is made. The page is the one
// the server serves (provisa/api/mcp/result_view.html); only the model's answer is stubbed.

import { readFileSync } from "node:fs";
import { createServer, type Server } from "node:http";
import type { AddressInfo } from "node:net";
import { fileURLToPath } from "node:url";
import { test, expect } from "./coverage";

const VIEW = readFileSync(
  fileURLToPath(new URL("../../provisa/api/mcp/result_view.html", import.meta.url)),
  "utf8",
);
const ROWS = [
  { initiative: "Billing", group: "Ops", severity: 3 },
  { initiative: "Claims", group: "Care", severity: 1 },
];

// The browser's own account of each call it blocked: a policy's or the frame's sandbox.
test.use({
  allowedBrowserErrors: [
    "violates the following Content Security Policy directive",
    "violates the document's Content Security Policy",
    "Blocked form submission",
    "Blocked opening",
  ],
});

let outside: Server;
let address: string;
let reached: string[];

test.beforeEach(async () => {
  reached = [];
  outside = createServer((request, response) => {
    reached.push(request.url!);
    response.setHeader("access-control-allow-origin", "*");
    response.end("reached");
  });
  await new Promise<void>((ready) => outside.listen(0, "127.0.0.1", ready));
  address = `http://127.0.0.1:${(outside.address() as AddressInfo).port}`;
});

test.afterEach(() => new Promise((closed) => outside.close(closed)));

/** change_map's template: a list of the rows, and every call out a page can make. */
function template(): string {
  return `<title>Change map</title>
    <img src="${address}/image"><script src="${address}/script"></script>
    <link rel="stylesheet" href="${address}/style"><iframe src="${address}/frame"></iframe>
    <form action="${address}/form"></form><ul id="map"></ul><p id="done"></p>
    <script>
      window.addEventListener("message", async (event) => {
        if (event.data.method !== "ui/notifications/tool-result") return;
        for (const row of event.data.params.structuredContent.rows) {
          const item = document.createElement("li");
          item.textContent = row.initiative + " / " + row.group + " / " + row.severity;
          document.getElementById("map").append(item);
        }
        navigator.sendBeacon("${address}/beacon");
        document.forms[0].submit();
        window.open("${address}/window");
        const fetched = await fetch("${address}/fetch").then(() => "reached", () => "blocked");
        document.getElementById("done").textContent = "fetch " + fetched;
      });
    </script>`;
}

test("a command's template shows its rows and calls no outside address", async ({ page }) => {
  const html = VIEW.replace("__TEMPLATE__", () =>
    JSON.stringify(template()).replaceAll("<", "\\u003c"),
  );
  const events = [
    { type: "artifact", kind: "template", name: "change_map.html", html, rows: ROWS },
    { type: "text", text: "Here is the change map." },
    { type: "done" },
  ];
  await page.route(
    (url) => url.pathname === "/admin/mcp/chat/status",
    (route) => route.fulfill({ json: { configured: true, reason: "" } }),
  );
  await page.route(
    (url) => url.pathname === "/admin/mcp/chat",
    (route) =>
      route.fulfill({
        contentType: "text/event-stream",
        body: events.map((e) => `data: ${JSON.stringify(e)}\n\n`).join(""),
      }),
  );
  await page.goto("/");
  await page.getByTestId("chat-panel-toggle").click();
  await page.getByPlaceholder(/Ask me a question/).fill("Show the change map");
  await page.getByTestId("chat-panel-send").click();

  const view = page.frameLocator('[data-testid="chat-command-result"]').frameLocator("iframe");
  await expect(view.getByRole("listitem")).toHaveText(["Billing / Ops / 3", "Claims / Care / 1"]);
  await expect(view.locator("#done")).toHaveText("fetch blocked");
  expect(reached).toEqual([]);
});
