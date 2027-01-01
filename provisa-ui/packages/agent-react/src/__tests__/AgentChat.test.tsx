// Copyright (c) 2026 Kenneth Stott
// Canary: ad8e534f-4359-448e-802d-b92349936d3e
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2468: an agent embedded in an application on another site. The server here answers as
// Provisa does: whoever has no token it takes is refused, and the agent's stream is its own.

import { useState } from "react";
import { act, cleanup, render, renderHook, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import {
  AgentChat,
  useAgentChat,
  type AgentChatOptions,
  type ChatEvent,
  type TemplateArtifact,
} from "../index.js";

const URL_OF = "https://data.example.com";
const OFFER = {
  name: "sales_desk",
  purpose: null,
  openingMessage: "I know the **sales** figures.",
  suggestedQuestions: ["How did May go?"],
};

interface Sent {
  path: string;
  init: RequestInit;
  headers: Record<string, string>;
  body: Record<string, unknown> | null;
}

let sent: Sent[];
/** Whose each token is; one not here is refused, as an expired one is. */
let people: Record<string, string>;
/** What each message to the chat is answered, in turn. */
let answers: ChatEvent[][];
let offer: () => Response;
/** What a confirmed command is answered. */
let commanded: unknown;

const json = (value: unknown, status = 200) =>
  new Response(JSON.stringify(value), {
    status,
    headers: { "Content-Type": "application/json" },
  });
const said = (text: string): ChatEvent[] => [{ type: "text", text }, { type: "done" }];
const chats = () => sent.filter((s) => s.path === "/admin/mcp/chat");

beforeEach(() => {
  sent = [];
  people = { t1: "ada" };
  answers = [];
  offer = () => json(OFFER);
  commanded = { ok: true };
  vi.stubGlobal("fetch", async (url: string, init: RequestInit) => {
    init.signal?.throwIfAborted();
    expect(url.startsWith(`${URL_OF}/`)).toBe(true);
    const path = url.slice(URL_OF.length);
    const headers = init.headers as Record<string, string>;
    const person = people[headers.Authorization.replace("Bearer ", "")];
    if (path !== "/auth/me")
      sent.push({
        path,
        init,
        headers,
        body: init.body === undefined ? null : JSON.parse(init.body as string),
      });
    if (person === undefined) return json({ detail: "expired" }, 401);
    if (path === "/auth/me") return json({ user_id: person });
    if (path === "/admin/agents/sales_desk") return offer();
    if (path === "/admin/mcp/call-command") return json(commanded);
    if (path === "/admin/mcp/chat") {
      const events = answers.shift();
      if (events === undefined) throw new Error("the chat was asked once too often");
      return new Response(events.map((e) => `data: ${JSON.stringify(e)}\n\n`).join(""));
    }
    return json({ ok: true });
  });
});
afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

const options = (more: Partial<AgentChatOptions> = {}): AgentChatOptions => ({
  url: URL_OF,
  agent: "sales_desk",
  getToken: async () => "t1",
  ...more,
});
const ask = async (text: string) => {
  await userEvent.type(await screen.findByRole("textbox"), text);
  await userEvent.click(screen.getByRole("button", { name: "Send" }));
};

describe("the same agent", () => {
  it("opens with its opening message and suggested questions, and answers one", async () => {
    answers = [said("May was **good**.")];
    render(<AgentChat {...options({ context: { invoice: 42 } })} />);
    expect((await screen.findByText("sales")).tagName).toBe("STRONG");
    await userEvent.click(screen.getByRole("button", { name: "How did May go?" }));
    expect((await screen.findByText("good")).tagName).toBe("STRONG");
    const [chat] = chats();
    expect(chat.body).toEqual({
      format: 1,
      messages: [{ role: "user", content: "How did May go?" }],
      agent: "sales_desk",
      context: { invoice: 42 },
      attachments: [],
    });
  });

  it("is asked as the person signed in, with no cookie and no role named", async () => {
    answers = [said("Yes.")];
    render(<AgentChat {...options({ organization: "acme", environment: "staging" })} />);
    await ask("Well?");
    await screen.findByText("Yes.");
    for (const { headers, init, body } of sent) {
      expect(headers.Authorization).toBe("Bearer t1");
      expect(headers["X-Org-Provisa"]).toBe("acme");
      expect(headers["X-Provisa-Env"]).toBe("staging");
      expect(init.credentials).toBe("omit");
      expect(Object.keys(headers).map((h) => h.toLowerCase())).not.toContain("x-provisa-role");
      expect(body ?? {}).not.toHaveProperty("role");
    }
  });

  it("says what the application has on screen as it is when each message is sent", async () => {
    answers = [said("One."), said("Two.")];
    const { rerender } = render(<AgentChat {...options({ context: "invoice 1" })} />);
    await ask("First");
    await screen.findByText("One.");
    rerender(<AgentChat {...options({ context: "invoice 2" })} />);
    await ask("Second");
    await screen.findByText("Two.");
    expect(chats().map((c) => c.body?.context)).toEqual(["invoice 1", "invoice 2"]);
  });

  it("draws the results an update made, and says with the next message what they show", async () => {
    const version = {
      shows: "May",
      changed: "the month",
      at: "2026-12-25T00:00:00Z",
      now: { month: "May" },
      results: {
        sales: { type: "rows" as const, columns: ["region"], value: [{ region: "North" }] },
      },
    };
    answers = [[{ type: "results", version }, ...said("Done.")], said("North.")];
    render(<AgentChat {...options()} />);
    await ask("May");
    expect(await screen.findByRole("cell", { name: "North" })).toBeTruthy();
    await ask("Which?");
    await screen.findByText("North.");
    expect(chats()[1].body?.showing).toEqual({ month: "May" });
  });

  it("draws neither a picture nor a page of Provisa's that an answer names", async () => {
    answers = [said("![seen](https://x.example/p.png) [table](/tables) [out](https://y.example)")];
    const { container } = render(<AgentChat {...options()} />);
    await ask("Show");
    const out = await screen.findByRole("link", { name: "out" });
    expect(out.getAttribute("rel")).toContain("noopener");
    expect(screen.queryByRole("link", { name: "table" })).toBeNull();
    expect(container.querySelector("img")).toBeNull();
  });
});

/** REQ-2466: a command's result in the command's own template. */
const TEMPLATE: TemplateArtifact = {
  kind: "template",
  name: "change_map.html",
  html: "<p>map</p>",
  rows: [{ initiative: "Billing", severity: 3 }],
};

describe("a command's result in its template (REQ-2466)", () => {
  it("is drawn in a frame that may only run scripts, and given the rows alone", async () => {
    answers = [[{ type: "artifact", ...TEMPLATE }, { type: "text", text: "The map." }, { type: "done" }]];
    render(<AgentChat {...options()} />);
    await ask("Show the map");
    const frame = (await screen.findByTestId("chat-command-result")) as HTMLIFrameElement;
    expect(frame.getAttribute("sandbox")).toBe("allow-scripts");
    expect(frame.getAttribute("srcdoc")).toBe(TEMPLATE.html);
    expect(frame.title).toBe("Command result: change_map.html");
    const page = frame.contentWindow!;
    const post = vi.spyOn(page, "postMessage").mockImplementation(() => undefined);
    const says = (source: Window, data: object) =>
      act(() => {
        window.dispatchEvent(new MessageEvent("message", { source, data }));
      });
    says(page, { jsonrpc: "2.0", id: 1, method: "ui/initialize", params: {} });
    expect(post.mock.lastCall![0]).toMatchObject({ id: 1, result: { hostCapabilities: {} } });
    says(page, { jsonrpc: "2.0", method: "ui/notifications/initialized", params: {} });
    expect(post.mock.lastCall![0]).toMatchObject({
      method: "ui/notifications/tool-result",
      params: { structuredContent: { rows: TEMPLATE.rows } },
    });
    says(page, { jsonrpc: "2.0", id: 2, method: "tools/call", params: { name: "run_sql" } });
    says(window, { jsonrpc: "2.0", id: 3, method: "ui/initialize", params: {} });
    expect(post).toHaveBeenCalledTimes(2);
  });
});

const pausing = (name: string, input: Record<string, unknown>): ChatEvent[] => [
  {
    type: "awaiting_client_tools",
    assistant_content: [{ type: "tool_use", id: "c1", name, input }],
    server_tool_results: [],
    pending: [{ id: "c1", name, input }],
    prior_messages: [],
  },
];
/** What the model was told of the call it paused on. */
const told = () => {
  const turns = chats()[1].body?.messages as { content: { content: string }[] }[];
  return JSON.parse(turns[turns.length - 1].content[0].content) as Record<string, unknown>;
};

describe("what it asks of the person", () => {
  const command = {
    method: "POST",
    path: "/admin/mcp/call-command",
    body: { name: "refund", arguments: { invoice: 42 } },
    summary: "Refund invoice 42",
  };

  it("sends a change only once it is confirmed, and as the person", async () => {
    answers = [pausing("admin_request", command), said("Refunded.")];
    render(<AgentChat {...options()} />);
    await ask("Refund it");
    const dialog = await screen.findByRole("alertdialog");
    expect(within(dialog).getByText("Refund invoice 42")).toBeTruthy();
    expect(dialog.textContent).toContain('"invoice": 42');
    expect(sent.some((s) => s.path === command.path)).toBe(false);
    await userEvent.click(within(dialog).getByRole("button", { name: "Confirm" }));
    await screen.findByText("Refunded.");
    const [made] = sent.filter((s) => s.path === command.path);
    expect(made.body).toEqual(command.body);
    expect(made.headers.Authorization).toBe("Bearer t1");
    expect(told().success).toBe(true);
  });

  it("shows a confirmed command's template, and tells the model its rows alone", async () => {
    commanded = { rows: TEMPLATE.rows, artifact: TEMPLATE };
    answers = [pausing("admin_request", command), said("Shown.")];
    render(<AgentChat {...options()} />);
    await ask("Map it");
    const dialog = await screen.findByRole("alertdialog");
    await userEvent.click(within(dialog).getByRole("button", { name: "Confirm" }));
    await screen.findByText("Shown.");
    const frame = screen.getByTestId("chat-command-result");
    expect(frame.getAttribute("srcdoc")).toBe(TEMPLATE.html);
    const answer = told();
    expect(answer.success).toBe(true);
    expect(answer).not.toHaveProperty("artifact");
    expect(answer.message).toContain("Billing");
    expect(answer.message).not.toContain("<p>map</p>");
  });

  it("sends nothing when it is cancelled", async () => {
    answers = [pausing("admin_request", command), said("Left as it was.")];
    render(<AgentChat {...options()} />);
    await ask("Refund it");
    const dialog = await screen.findByRole("alertdialog");
    await userEvent.click(within(dialog).getByRole("button", { name: "Cancel" }));
    await screen.findByText("Left as it was.");
    expect(sent.some((s) => s.path === command.path)).toBe(false);
    expect(told().success).toBe(false);
  });

  it.each([
    ["admin_request", { ...command, path: "/admin/users" }],
    ["admin_request", { ...command, path: "//elsewhere.example/admin/mcp/call-command" }],
    ["admin_request", { ...command, method: "DELETE" }],
    ["navigate", { route: "/tables" }],
  ])("does nothing else the model names: %s %o", async (name, input) => {
    answers = [pausing(name, input), said("It could not.")];
    render(<AgentChat {...options()} />);
    await ask("Go on");
    await screen.findByText("It could not.");
    expect(told().success).toBe(false);
    expect(sent.map((s) => s.path)).toEqual([
      "/admin/agents/sales_desk",
      "/admin/mcp/chat",
      "/admin/mcp/chat",
    ]);
  });

  it("puts a choice to the person and answers with what they picked", async () => {
    answers = [
      pausing("present_choice", { question: "Which?", mode: "single", options: ["A", "B"] }),
      said("B it is."),
    ];
    render(<AgentChat {...options()} />);
    await ask("Help me");
    await userEvent.click(await screen.findByRole("radio", { name: "B" }));
    await userEvent.click(screen.getByRole("button", { name: "Submit" }));
    await screen.findByText("B it is.");
    expect(told().selected).toBe("B");
  });
});

describe("the person is the one signed in to the application", () => {
  it("asks for a new token when one expired, and shows nothing until it has it", async () => {
    answers = [said("The first answer."), said("The second.")];
    let give: (token: string) => void = () => {};
    let token = "t1";
    const getToken = vi.fn(({ refused }: { refused: boolean }) =>
      refused ? new Promise<string>((resolve) => (give = resolve)) : Promise.resolve(token),
    );
    render(<AgentChat {...options({ getToken })} />);
    await ask("One");
    await screen.findByText("The first answer.");
    people = { t2: "ada" };
    await ask("Two");
    expect(await screen.findByText("Waiting for you to sign in.")).toBeTruthy();
    expect(screen.queryByText("The first answer.")).toBeNull();
    token = "t2";
    await act(async () => give("t2"));
    expect(await screen.findByText("The second.")).toBeTruthy();
    expect(screen.getByText("The first answer.")).toBeTruthy();
  });

  it("sends nothing and asks twice at most when there is no token", async () => {
    const getToken = vi.fn(async () => null);
    render(<AgentChat {...options({ getToken })} />);
    await screen.findByText("Waiting for you to sign in.");
    await waitFor(() =>
      expect(getToken.mock.calls).toEqual([[{ refused: false }], [{ refused: true }]]),
    );
    expect(sent).toEqual([]);
    expect(screen.queryByRole("textbox")).toBeNull();
  });

  it("keeps what waits to be said until the person is signed in again", async () => {
    answers = [pausing("present_choice", { question: "Sure?", mode: "yes_no" })];
    let token: string | null = "t1";
    const getToken = vi.fn(async () => token);
    const { result } = renderHook(() => useAgentChat(options({ getToken })));
    await waitFor(() => expect(result.current.access).toBe("open"));
    act(() => result.current.say("One"));
    await waitFor(() => expect(result.current.choice).not.toBeNull());
    act(() => result.current.say("Two"));
    token = null;
    getToken.mockClear();
    act(() => result.current.choose(true));
    await waitFor(() => expect(result.current.busy).toBe(false));
    expect(result.current.access).toBe("sign_in");
    expect(getToken).toHaveBeenCalledTimes(2);
    token = "t1";
    act(() => result.current.reopen());
    await waitFor(() => expect(result.current.access).toBe("open"));
    expect(result.current.queue.map((q) => q.text)).toEqual(["Two"]);
  });

  it("saves a file Provisa serves as the person", async () => {
    const link = `${URL_OF}/data/redirect-file/a.csv`;
    answers = [
      [
        {
          type: "artifact",
          kind: "file",
          redirect_url: link,
          row_count: 9,
          expires_in: null,
          content_type: "text/csv",
        },
        { type: "done" },
      ],
    ];
    const saved: string[] = [];
    vi.spyOn(HTMLAnchorElement.prototype, "click").mockImplementation(function (
      this: HTMLAnchorElement,
    ) {
      saved.push(this.download);
    });
    vi.stubGlobal(
      "URL",
      Object.assign(URL, { createObjectURL: () => "blob:a", revokeObjectURL: () => {} }),
    );
    render(<AgentChat {...options()} />);
    await ask("All of it");
    await userEvent.click(await screen.findByRole("button", { name: "Download: 9 rows" }));
    await waitFor(() => expect(saved).toEqual(["a.csv"]));
    const asked = sent[sent.length - 1];
    expect(asked.path).toBe("/data/redirect-file/a.csv");
    expect(asked.headers.Authorization).toBe("Bearer t1");
  });

  it("opens once the person signed in", async () => {
    let token: string | null = null;
    render(<AgentChat {...options({ getToken: async () => token })} />);
    await screen.findByText("Waiting for you to sign in.");
    token = "t1";
    await userEvent.click(screen.getByRole("button", { name: "Try again" }));
    expect(await screen.findByRole("textbox")).toBeTruthy();
  });

  it("sends none of one person's conversation as another", async () => {
    answers = [said("For Ada alone."), said("Hello, Bo.")];
    people = { t1: "ada", t2: "bo" };
    let token = "t1";
    render(<AgentChat {...options({ getToken: async () => token })} />);
    await ask("One");
    await screen.findByText("For Ada alone.");
    token = "t2";
    await ask("Two");
    await waitFor(() => expect(screen.queryByText("For Ada alone.")).toBeNull());
    expect(chats()).toHaveLength(1);
    await ask("Three");
    await screen.findByText("Hello, Bo.");
    expect(chats()[1].body?.messages).toEqual([{ role: "user", content: "Three" }]);
  });

  it("says by name that the site is not listed", async () => {
    const refusal = "The agent 'sales_desk' may not be embedded in https://elsewhere.example";
    offer = () => json({ detail: refusal, code: "agents.site_not_listed" }, 403);
    render(<AgentChat {...options()} />);
    expect((await screen.findByRole("alert")).textContent).toBe(refusal);
    expect(screen.queryByRole("textbox")).toBeNull();
  });
});

describe("the hook", () => {
  it("gives the conversation to the application's own components", async () => {
    answers = [said("Ten.")];
    function Own() {
      const chat = useAgentChat(options());
      const [text, setText] = useState("");
      return (
        <div>
          <h1>{chat.agent?.openingMessage}</h1>
          <input value={text} onChange={(e) => setText(e.target.value)} />
          <button onClick={() => chat.say(text)}>Go</button>
          {chat.messages.map((m, i) => (
            <pre key={i}>{`${m.role}: ${m.text}`}</pre>
          ))}
        </div>
      );
    }
    const { container } = render(<Own />);
    await screen.findByText(OFFER.openingMessage);
    await userEvent.type(screen.getByRole("textbox"), "How many?");
    await userEvent.click(screen.getByRole("button", { name: "Go" }));
    expect(await screen.findByText("assistant: Ten.")).toBeTruthy();
    expect(container.querySelector("[class*=provisa]")).toBeNull();
  });

  it("begins again with another agent", async () => {
    answers = [said("Ten.")];
    const { result, rerender } = renderHook((o: AgentChatOptions) => useAgentChat(o), {
      initialProps: options(),
    });
    await waitFor(() => expect(result.current.access).toBe("open"));
    act(() => result.current.say("How many?"));
    await waitFor(() => expect(result.current.messages).toHaveLength(2));
    rerender(options({ agent: "stock_desk" }));
    await waitFor(() => expect(result.current.messages).toHaveLength(0));
    expect(sent[sent.length - 1].path).toBe("/admin/agents/stock_desk");
  });
});
