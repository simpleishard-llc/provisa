// Copyright (c) 2026 Kenneth Stott
// Canary: 2d7b9e41-6c35-4a8f-91e2-b4f0c5a83d17
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

/**
 * REQ-2436 scenario: given a SQL statement with a syntax error and the error shown under the
 * editor; when the reader chooses Ask Polly on the error and then Fix; then a box anchored to the
 * error streams Polly's corrected statement; when they choose Replace selection; then the editor
 * holds the corrected statement, not run; and the exchange appears in Polly's panel.
 *
 * The editor is the real CodeMirror, so Replace is proved on the editor's own document.
 */

import { describe, it, expect, vi, beforeEach } from "vitest";
import { act, render, screen, waitFor, within } from "../../test-utils/render";
import userEvent from "@testing-library/user-event";
import { Fragment } from "react";
import { EditorView } from "@codemirror/view";

vi.mock("../../api/favorites", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../../api/favorites")>()),
  fetchFavorites: vi.fn(async () => ({ favorites: [] })),
}));
vi.mock("react-router-dom", () => ({
  MemoryRouter: ({ children }: { children: React.ReactNode }) => <Fragment>{children}</Fragment>,
  useSearchParams: () => [new URLSearchParams(), vi.fn()],
  useNavigate: () => vi.fn(),
  useLocation: () => ({ state: null, pathname: "/sql", search: "", hash: "", key: "x" }),
}));

const idbStore = vi.hoisted(() => new Map<string, unknown>());
vi.mock("idb-keyval", () => ({
  get: vi.fn(async (k: string) => idbStore.get(k)),
  set: vi.fn(async (k: string, v: unknown) => void idbStore.set(k, v)),
  del: vi.fn(async (k: string) => void idbStore.delete(k)),
}));
const checkedDomains = vi.hoisted(() => new Set<string>());
vi.mock("../../context/DomainFilterContext", () => ({
  useDomainFilter: () => ({
    checkedDomains,
    domains: [],
    domainsEnabled: true,
    domainsPending: false,
  }),
}));
const analyst = { id: "analyst", capabilities: ["chat"], domain_access: ["*"] };
vi.mock("../../context/AuthContext", () => ({
  useAuth: () => ({
    role: analyst,
    selectedRoles: [analyst],
    givenName: null,
    familyName: null,
    displayName: "analyst",
    email: null,
    picture: null,
  }),
}));
const chatRight = vi.hoisted(() => ({ held: true }));
vi.mock("../../hooks/useCapability", () => ({
  useCapability: (cap: string) => (cap === "chat" ? chatRight.held : true),
}));
vi.mock("../../hooks/useAdminQueries", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../../hooks/useAdminQueries")>()),
  useRoles: () => ({ roles: [{ id: "analyst" }], loading: false, refetch: vi.fn() }),
  useDomains: () => ({ domains: [], loading: false, refetch: vi.fn() }),
  useTables: () => ({ tables: [], loading: false, refetch: vi.fn() }),
  useRelationships: () => ({ relationships: [], loading: false, refetch: vi.fn() }),
  useRegisterTable: () => ({ registerTable: vi.fn(), loading: false }),
  useUpdateTable: () => ({ updateTable: vi.fn(), loading: false }),
}));
vi.mock("../../lib/viewDomains", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../../lib/viewDomains")>()),
  useViewDomainsRead: () => () => null,
}));

import { SqlPage } from "../SqlPage";
import { ChatPanel } from "../../components/ChatPanel";
import { InlinePollyStatus } from "../../components/InlinePolly";

const BROKEN = "SELECT name FORM pets";
const FIXED = "SELECT name FROM pets";
const ERROR = 'syntax error at or near "FORM"';

const json = (body: unknown) =>
  new Response(JSON.stringify(body), { headers: { "content-type": "application/json" } });

function sse(events: unknown[]): Response {
  return new Response(events.map((e) => `data: ${JSON.stringify(e)}\n\n`).join(""));
}

interface Seen {
  runs: number;
  chats: { messages: { role: string; content: unknown }[] }[];
  answerChat: ((r: Response) => void)[];
}

function serve(configured = true): Seen {
  const seen: Seen = { runs: 0, chats: [], answerChat: [] };
  vi.stubGlobal(
    "fetch",
    vi.fn(async (url: string, init?: RequestInit) => {
      const u = String(url);
      if (u.endsWith("/admin/mcp/chat/status")) return json({ configured, reason: null });
      if (u.endsWith("/admin/mcp/chat")) {
        seen.chats.push(JSON.parse(String(init?.body)));
        return new Promise<Response>((resolve) => seen.answerChat.push(resolve));
      }
      if (u.endsWith("/data/sql/statements"))
        return json({ statements: [JSON.parse(String(init?.body)).sql] });
      if (u.endsWith("/data/sql") && init?.method === "POST") {
        seen.runs += 1;
        return json({
          results: [
            {
              statement: BROKEN,
              warnings: [],
              error: { status: 400, body: { detail: ERROR } },
            },
          ],
        });
      }
      if (u.endsWith("/data/sql/approved-joins")) return json({ joins: [] });
      if (u.includes("/query/nl/mode")) return json({ choices: ["api", "sql_cypher"] });
      return json({});
    }),
  );
  return seen;
}

/** A turn's text as the model is sent it. */
function said(content: unknown): string {
  expect(typeof content).toBe("string");
  return content as string;
}

function editor(): EditorView {
  const dom = document.querySelector<HTMLElement>(".cm-editor");
  expect(dom).not.toBeNull();
  const view = EditorView.findFromDOM(dom!);
  expect(view).not.toBeNull();
  return view!;
}

function setStatement(text: string) {
  const view = editor();
  act(() => {
    view.dispatch({ changes: { from: 0, to: view.state.doc.length, insert: text } });
  });
}

async function renderPage() {
  render(
    <>
      <SqlPage />
      <ChatPanel />
      <InlinePollyStatus />
    </>,
  );
  await waitFor(() => expect(document.querySelector(".cm-editor")).not.toBeNull());
}

async function runBroken(seen: Seen) {
  setStatement(BROKEN);
  await userEvent.click(screen.getByTestId("sql-run"));
  expect(await screen.findByTestId("sql-results-error")).toHaveTextContent(ERROR);
  expect(seen.runs).toBe(1);
}

describe("inline Polly on a SQL error (REQ-2436)", () => {
  beforeEach(() => {
    localStorage.clear();
    idbStore.clear();
    chatRight.held = true;
  });

  it("fixes the statement in place: Fix streams, Replace writes the editor, nothing runs", async () => {
    const seen = serve();
    await renderPage();
    await runBroken(seen);

    await userEvent.click(await screen.findByTestId("sql-error-ask-polly"));
    const box = await screen.findByTestId("inline-polly");
    await userEvent.click(within(box).getByTestId("inline-polly-fix"));

    await waitFor(() => expect(seen.chats).toHaveLength(1));
    const asked = said(seen.chats[0].messages.at(-1)!.content);
    expect(asked).toContain(ERROR);
    expect(asked).toContain(BROKEN);

    // Streaming: Stop stands in the box until her answer ends; nothing is offered to apply yet.
    expect(await within(box).findByTestId("inline-polly-stop")).toBeInTheDocument();
    expect(within(box).queryByTestId("inline-polly-replace")).toBeNull();
    await act(async () =>
      seen.answerChat[0](
        sse([
          { type: "text", text: "FORM should be FROM:\n\n```sql\n" + FIXED + "\n```" },
          { type: "done" },
        ]),
      ),
    );
    expect(await within(box).findByTestId("inline-polly-answer")).toHaveTextContent(FIXED);
    expect(editor().state.doc.toString()).toBe(BROKEN);

    await userEvent.click(await within(box).findByTestId("inline-polly-replace"));
    expect(editor().state.doc.toString()).toBe(FIXED);
    expect(screen.queryByTestId("inline-polly")).toBeNull();
    expect(seen.runs).toBe(1);

    // The exchange is Polly's: her panel shows the question and the answer.
    await userEvent.click(screen.getByTestId("chat-panel-toggle"));
    const panel = await screen.findByTestId("chat-panel");
    const texts = within(panel)
      .getAllByTestId("chat-message")
      .map((m) => m.textContent ?? "");
    expect(texts).toHaveLength(2);
    expect(texts[0]).toContain(ERROR);
    expect(texts[1]).toContain(FIXED);
  });

  it("writes nothing when the editor no longer holds what was asked about", async () => {
    const seen = serve();
    await renderPage();
    await runBroken(seen);
    await userEvent.click(await screen.findByTestId("sql-error-ask-polly"));
    await userEvent.click(await screen.findByTestId("inline-polly-fix"));
    await waitFor(() => expect(seen.answerChat).toHaveLength(1));
    await act(async () =>
      seen.answerChat[0](sse([{ type: "text", text: "```sql\n" + FIXED + "\n```" }])),
    );
    setStatement("SELECT 1");
    await userEvent.click(await screen.findByTestId("inline-polly-replace"));
    expect(await screen.findByTestId("inline-polly-not-written")).toBeInTheDocument();
    expect(editor().state.doc.toString()).toBe("SELECT 1");
  });

  it("Insert below adds the statement under the selection's last line", async () => {
    const seen = serve();
    await renderPage();
    await runBroken(seen);
    await userEvent.click(await screen.findByTestId("sql-error-ask-polly"));
    await userEvent.click(await screen.findByTestId("inline-polly-fix"));
    await waitFor(() => expect(seen.answerChat).toHaveLength(1));
    await act(async () =>
      seen.answerChat[0](sse([{ type: "text", text: "```sql\n" + FIXED + "\n```" }])),
    );
    await userEvent.click(await screen.findByTestId("inline-polly-insert"));
    expect(editor().state.doc.toString()).toBe(`${BROKEN}\n${FIXED}`);
  });

  it("Escape closes the box and returns focus to where it was opened", async () => {
    const seen = serve();
    await renderPage();
    await runBroken(seen);
    const trigger = await screen.findByTestId("sql-error-ask-polly");
    await userEvent.click(trigger);
    const box = await screen.findByTestId("inline-polly");
    expect(box.contains(document.activeElement)).toBe(true);
    await userEvent.keyboard("{Escape}");
    expect(screen.queryByTestId("inline-polly")).toBeNull();
    expect(document.activeElement).toBe(trigger);
  });

  it("Escape still closes the box while she answers and after, returning focus", async () => {
    const seen = serve();
    await renderPage();
    await runBroken(seen);
    const trigger = await screen.findByTestId("sql-error-ask-polly");
    await userEvent.click(trigger);
    await userEvent.click(await screen.findByTestId("inline-polly-fix"));
    await waitFor(() => expect(seen.answerChat).toHaveLength(1));
    const box = screen.getByTestId("inline-polly");
    expect(box.contains(document.activeElement)).toBe(true);
    await act(async () =>
      seen.answerChat[0](sse([{ type: "text", text: "```sql\n" + FIXED + "\n```" }])),
    );
    await within(box).findByTestId("inline-polly-replace");
    expect(box.contains(document.activeElement)).toBe(true);
    await userEvent.keyboard("{Escape}");
    expect(screen.queryByTestId("inline-polly")).toBeNull();
    expect(document.activeElement).toBe(trigger);
    expect(editor().state.doc.toString()).toBe(BROKEN);
  });

  it("Escape closes the box while the answer streams", async () => {
    const seen = serve();
    await renderPage();
    await runBroken(seen);
    const trigger = await screen.findByTestId("sql-error-ask-polly");
    await userEvent.click(trigger);
    await userEvent.click(await screen.findByTestId("inline-polly-fix"));
    await waitFor(() => expect(seen.answerChat).toHaveLength(1));
    await screen.findByTestId("inline-polly-stop");
    await userEvent.keyboard("{Escape}");
    expect(screen.queryByTestId("inline-polly")).toBeNull();
    expect(document.activeElement).toBe(trigger);
    await act(async () => seen.answerChat[0](sse([{ type: "text", text: "late" }])));
  });

  it("an error is asked about the whole text, whatever is selected, and Fix replaces it whole", async () => {
    const seen = serve();
    await renderPage();
    await runBroken(seen);
    const view = editor();
    // One word selected (FORM): the error is still the statement's.
    act(() => view.dispatch({ selection: { anchor: 12, head: 16 } }));
    await userEvent.click(await screen.findByTestId("sql-error-ask-polly"));
    await userEvent.click(await screen.findByTestId("inline-polly-fix"));
    await waitFor(() => expect(seen.chats).toHaveLength(1));
    expect(said(seen.chats[0].messages.at(-1)!.content)).toContain(BROKEN);
    await act(async () =>
      seen.answerChat[0](sse([{ type: "text", text: "```sql\n" + FIXED + "\n```" }])),
    );
    await userEvent.click(await screen.findByTestId("inline-polly-replace"));
    expect(editor().state.doc.toString()).toBe(FIXED);
  });

  it("a batch's error is asked about every statement, and its fix replaces the batch", async () => {
    const seen = serve();
    await renderPage();
    setStatement(`SELECT 1;\n${BROKEN}`);
    await userEvent.click(screen.getByTestId("sql-run"));
    await screen.findByTestId("sql-results-error");
    await userEvent.click(await screen.findByTestId("sql-error-ask-polly"));
    await userEvent.click(await screen.findByTestId("inline-polly-fix"));
    await waitFor(() => expect(seen.chats).toHaveLength(1));
    expect(said(seen.chats[0].messages.at(-1)!.content)).toContain(`SELECT 1;\n${BROKEN}`);
    const batch = `SELECT 1;\n${FIXED}`;
    await act(async () =>
      seen.answerChat[0](sse([{ type: "text", text: "```sql\n" + batch + "\n```" }])),
    );
    await userEvent.click(await screen.findByTestId("inline-polly-replace"));
    expect(editor().state.doc.toString()).toBe(batch);
  });

  it("the editor's selection is asked about from the editor, and the shortcut opens the box", async () => {
    const seen = serve();
    await renderPage();
    setStatement(`SELECT 1;\n${BROKEN}`);
    const view = editor();
    act(() => {
      view.dispatch({ selection: { anchor: 10, head: 10 + BROKEN.length } });
      view.focus();
    });
    // The tooltip names the keys; the shortcut presses the editor's own trigger.
    expect(await screen.findByTestId("sql-ask-polly")).toHaveAttribute("aria-keyshortcuts");
    await userEvent.keyboard("{Control>}'{/Control}");
    const box = await screen.findByTestId("inline-polly");
    await userEvent.click(within(box).getByTestId("inline-polly-fix"));
    await waitFor(() => expect(seen.chats).toHaveLength(1));
    const asked = said(seen.chats[0].messages.at(-1)!.content);
    expect(asked).toContain(BROKEN);
    expect(asked).not.toContain("SELECT 1;");
    await act(async () =>
      seen.answerChat[0](sse([{ type: "text", text: "```sql\n" + FIXED + "\n```" }])),
    );
    await userEvent.click(await within(box).findByTestId("inline-polly-replace"));
    expect(editor().state.doc.toString()).toBe(`SELECT 1;\n${FIXED}`);
  });

  it("is not offered when Polly's model is not configured", async () => {
    const seen = serve(false);
    await renderPage();
    await runBroken(seen);
    await act(async () => new Promise((r) => setTimeout(r, 20)));
    expect(screen.queryByTestId("sql-error-ask-polly")).toBeNull();
    expect(screen.queryByTestId("sql-ask-polly")).toBeNull();
  });

  it("is not offered without the chat right", async () => {
    chatRight.held = false;
    const seen = serve();
    await renderPage();
    await runBroken(seen);
    await act(async () => new Promise((r) => setTimeout(r, 20)));
    expect(screen.queryByTestId("sql-error-ask-polly")).toBeNull();
  });
});
