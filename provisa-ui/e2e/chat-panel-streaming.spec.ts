// Copyright (c) 2026 Kenneth Stott
// Canary: 7d3f9a12-6c4e-4b8a-9f1d-2e6c8b0a4f57
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

import { test, expect } from "./coverage";

/**
 * REQ-1838/1839: a real live-model turn through the DOCKED ChatPanel (useMcpChat.ts's streamOnce),
 * not the /explore page — McpExplorePage.tsx has its OWN separate fetch/reader implementation, so
 * a bug in useMcpChat.ts's SSE consumption would NOT be caught by exercising /explore instead.
 *
 * Reported live: with a real Anthropic key, the chat panel would render the first word or two of
 * a streamed reply (e.g. "Let") and then freeze — Chrome's Network > EventStream tab showed the
 * server continuing to deliver dozens of further, genuinely different text-delta events all the
 * way to a clean `{"type":"done"}`, and no console error was ever thrown, so the browser's own
 * network layer received everything; only the on-screen message stopped growing. This test
 * polls the rendered message text over time and asserts it actually grows well past a first
 * fragment and reaches a substantial final length — the exact way that bug would fail.
 *
 * Needs a live OPENROUTER_API_KEY (repo-root .env, loaded by playwright.config.ts; the ui-e2e-core
 * workflow passes the repo secret) and fails by name without one: the e2e config chooses Haiku
 * through OpenRouter for mcp_chat (e2e/liveModel.ts), so this test only needs the key.
 */

test.describe("ChatPanel streaming does not freeze mid-reply", () => {
  // A worker's first page pays the dev server's cold compile (run 39809397086: 33 s to load
  // /sources, 43 s more before the chat toggle could be clicked), and a live turn is then given 120 s
  // to finish: the 90 s default could not hold the waits written here.
  test.describe.configure({ timeout: 300_000 });
  // A live model is the point of these tests, so a missing key fails them by name rather than
  // skipping them: a skip here hid that the CI lane never passed the key, and the spec never ran.
  test.beforeEach(() => {
    expect(
      process.env.OPENROUTER_API_KEY,
      "OPENROUTER_API_KEY is not set: repo-root .env locally; ui-e2e-core.yml passes the repo secret",
    ).toBeTruthy();
  });

  test("a real multi-round turn keeps growing until it finishes, not stuck on the first word", async ({
    page,
  }) => {
    // The bodies of the turn's /admin/mcp/chat responses, read from a clone so the panel still
    // consumes its own stream as it arrives. A round's text is sent whole when the round ends
    // (REQ-1823, amended 2026-10-22), so a fast model can finish the turn before any fixed
    // snapshot: what the panel shows is checked against what the server sent instead.
    await page.addInitScript(() => {
      const bodies: Promise<string>[] = [];
      (window as unknown as { __chatBodies: Promise<string>[] }).__chatBodies = bodies;
      const original = window.fetch.bind(window);
      window.fetch = async (...args: Parameters<typeof fetch>) => {
        const resp = await original(...args);
        const url = args[0] instanceof Request ? args[0].url : String(args[0]);
        if (new URL(url, location.href).pathname.endsWith("/admin/mcp/chat")) {
          bodies.push(resp.clone().text());
        }
        return resp;
      };
    });
    await page.goto("/sources");

    await page.getByTestId("chat-panel-toggle").click();
    const panel = page.getByTestId("chat-panel");
    await expect(panel).toBeVisible({ timeout: 30000 });

    const textarea = panel.getByPlaceholder("Ask me a question, or tell me what to do.");
    await textarea.click();
    await textarea.fill(
      "List every schema in the catalog using your tools, then write a short paragraph " +
        "explaining what each one is for.",
    );
    const sendBtn = page.getByTestId("chat-panel-send");
    await sendBtn.click();
    // REQ-1795 (amended 2026-12-17): while Polly answers, Stop is an icon in the prompt box.
    const stop = page.getByTestId("chat-panel-stop");
    await expect(stop).toBeVisible({ timeout: 5000 });

    const lastMessage = panel.locator(".chat-message").last();

    // Real turns here run tool calls + adaptive thinking + a full explanation — budget generously.
    await expect(stop).toBeHidden({ timeout: 120000 });

    const finalText = await lastMessage.innerText();

    // The text events of the turn's last response: the reply the last bubble shows.
    const bodies = await page.evaluate(() =>
      Promise.all((window as unknown as { __chatBodies: Promise<string>[] }).__chatBodies),
    );
    expect(bodies.length).toBeGreaterThan(0);
    const sentText = bodies[bodies.length - 1]
      .split("\n\n")
      .map((block) => block.trim())
      .filter((line) => line.startsWith("data:"))
      .map((line) => JSON.parse(line.slice(5).trim()) as { type: string; text: string })
      .filter((ev) => ev.type === "text")
      .map((ev) => ev.text)
      .join("");

    // The exact failure mode reported live: frozen at a one- or two-word fragment (e.g. "Let")
    // while the server kept streaming dozens more distinct chunks underneath. A real explanation
    // of multiple schemas is unambiguously longer than that.
    expect(finalText.length).toBeGreaterThan(200);
    expect(finalText.trim().split(/\s+/).length).toBeGreaterThan(20);
    // A frozen bubble stops short of the reply's end: the last words the server sent are on
    // screen. Words are compared, as markdown renders its marks away (a link shows its label, not
    // its address).
    const words = (text: string) => (text.match(/[\p{L}\p{N}]+/gu) ?? []).join(" ");
    const sentWords = words(sentText.replace(/\[([^\]]*)\]\([^)]*\)/g, "$1")).split(" ");
    expect(sentWords.length).toBeGreaterThan(20);
    expect(words(finalText)).toContain(sentWords.slice(-8).join(" "));
  });

  /**
   * REQ-1823: each round of a multi-round tool-call turn gets its own message bubble. A round ends
   * when the model calls a CLIENT tool (useMcpChat.ts's loop: streamOnce returns `awaiting`, the
   * tool runs in the browser, and the next round streams into a fresh beginAssistantTurn()
   * placeholder) — present_choice is the one that waits on the user, so the test answers it between
   * the rounds. The regression was round two's text accumulating onto round one's bubble. Text the
   * model writes beside a tool call is never shown (chat.py: a round's text is sent only when the
   * round ends without a call), so round one shows only its question, and round two's text is the
   * only round text on screen.
   */
  test("each round of a client-tool turn streams into its own message bubble", async ({ page }) => {
    await page.goto("/sources");

    await page.getByTestId("chat-panel-toggle").click();
    const panel = page.getByTestId("chat-panel");
    await expect(panel).toBeVisible({ timeout: 30000 });

    const textarea = panel.getByPlaceholder("Ask me a question, or tell me what to do.");
    await textarea.click();
    await textarea.fill(
      'Follow these steps exactly and do nothing else. Step 1: write the sentence "ROUND-ONE ' +
        'asking." Step 2: call the present_choice tool with mode yes_no and the question ' +
        '"Proceed?". Step 3: after I answer, write the sentence "ROUND-TWO done." and stop.',
    );
    const sendBtn = page.getByTestId("chat-panel-send");
    await sendBtn.click();

    // Round one has ended: the turn is waiting on the client tool.
    const choice = page.getByTestId("chat-panel-choice-modal");
    await expect(choice).toBeVisible({ timeout: 120000 });
    const messages = panel.locator(".chat-message");
    // The prompt bubble names both sentences; only the assistant's bubbles are rounds.
    const PROMPT = "Follow these steps exactly";
    const roundOne = messages.filter({ hasText: "ROUND-ONE" }).filter({ hasNotText: PROMPT });
    // Round one's sentence was written beside its present_choice call, so it is not shown; the
    // question is.
    await expect(roundOne).toHaveCount(0);
    const question = messages.filter({ hasText: "Proceed?" }).filter({ hasNotText: PROMPT });
    await expect(question).toHaveCount(1);
    const beforeAnswer = await messages.count();

    await choice.getByRole("button", { name: "Yes", exact: true }).click();
    await expect(page.getByTestId("chat-panel-stop")).toBeHidden({ timeout: 120000 });

    const roundTwo = messages.filter({ hasText: "ROUND-TWO" }).filter({ hasNotText: PROMPT });
    await expect(roundTwo).toHaveCount(1);
    // Round two did not land on an earlier bubble: the question kept its own text, and round one's
    // hidden sentence did not surface with it.
    await expect(question).not.toContainText("ROUND-TWO");
    await expect(roundTwo).not.toContainText("ROUND-ONE");
    // Round two's bubble came after the answer: a new message, not an earlier one rewritten.
    const texts = await messages.allTextContents();
    const twoAt = texts.findIndex((t) => t.includes("ROUND-TWO") && !t.includes(PROMPT));
    expect(twoAt).toBeGreaterThanOrEqual(beforeAnswer);
  });

  /**
   * The maintainer's 400 "messages.2: user messages must have non-empty content": Polly asked with
   * present_choice, the user clicked off the choice without picking, and the NEXT typed message was
   * refused, the closed choice having been recorded as an empty user message. Closing it is now an
   * answer of its own, and the conversation goes on.
   */
  test("a choice closed without picking leaves the next message answerable", async ({ page }) => {
    await page.goto("/sources");

    await page.getByTestId("chat-panel-toggle").click();
    const panel = page.getByTestId("chat-panel");
    await expect(panel).toBeVisible({ timeout: 30000 });

    const textarea = panel.getByPlaceholder("Ask me a question, or tell me what to do.");
    await textarea.click();
    await textarea.fill(
      'Call the present_choice tool with mode yes_no and the question "Proceed?", and nothing ' +
        "else. After my answer, reply in one short sentence.",
    );
    const sendBtn = page.getByTestId("chat-panel-send");
    await sendBtn.click();

    const choice = page.getByTestId("chat-panel-choice-modal");
    await expect(choice).toBeVisible({ timeout: 120000 });
    // Clicked off the widget, on the overlay itself.
    await choice.click({ position: { x: 5, y: 5 } });
    await expect(choice).toBeHidden();
    await expect(panel.getByText("(closed without choosing)")).toBeVisible();
    await expect(page.getByTestId("chat-panel-stop")).toBeHidden({ timeout: 120000 });

    await textarea.fill('Reply with exactly the word "AFTER-CLOSE" and nothing else.');
    await sendBtn.click();
    await expect(
      panel
        .locator(".chat-message")
        .filter({ hasText: "AFTER-CLOSE" })
        .filter({ hasNotText: "Reply with" }),
    ).toHaveCount(1, { timeout: 120000 });
    await expect(page.getByTestId("chat-panel-stop")).toBeHidden({ timeout: 120000 });
    await expect(panel.getByTestId("chat-panel-error")).toHaveCount(0);
  });
});
