// Copyright (c) 2026 Kenneth Stott
// Canary: 6e1b9d47-2a83-4c5f-b0d6-8f4a3c7e2b19
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2433, POLLY ANSWER ACTIONS: each Polly message keeps Copy and gains floating actions: Retry on
// the last answer, Edit and resend on the reader's last question (both disabled while she answers),
// and for an answer holding a query, Open in its editor and, with that editor on screen, Insert at
// cursor, which inserts the query and does not run it.

import { describe, it, expect, vi, beforeEach, afterEach } from "vitest";
import { readFileSync } from "node:fs";
import { resolve } from "node:path";
import { useLocation } from "react-router-dom";
import { render, screen, waitFor, fireEvent, within } from "../test-utils/render";
import { ChatPanel } from "../components/ChatPanel";
import { queriesIn } from "../components/chatQueries";
import { useEditorInsert } from "../lib/editorInsert";
import { lastAskedIndex, type ChatMsg } from "../hooks/useMcpChat";
import { removeStored } from "../lib/browserStorage";
import { promptHistoryKey } from "../hooks/usePromptHistory";

vi.mock("../context/AuthContext", () => ({
  useAuth: () => ({
    role: { id: "analyst" },
    selectedRoles: [{ id: "analyst" }],
    givenName: "Ada",
    familyName: "Lovelace",
    displayName: null,
    email: null,
    picture: null,
    capabilities: [],
  }),
}));
vi.mock("../api/mcpChat", () => ({
  fetchMcpChatStatus: async () => ({ configured: true, reason: "" }),
}));
vi.mock("../mcp/readBack", () => ({
  readBack: async () => ({ shown: true, screen: null }),
}));

type Ev = Record<string, unknown>;
type Round = { send: (...events: Ev[]) => void; end: () => void };
type Body = { messages: { role: string; content: unknown }[] };

let rounds: Round[];
let bodies: Body[];
let fetchMock: ReturnType<typeof vi.spyOn>;

beforeEach(() => {
  rounds = [];
  bodies = [];
  removeStored(promptHistoryKey());
  fetchMock = vi.spyOn(globalThis, "fetch").mockImplementation(async (_url, init) => {
    bodies.push(JSON.parse(String(init?.body)));
    const encoder = new TextEncoder();
    const stream = new ReadableStream<Uint8Array>({
      start(controller) {
        init?.signal?.addEventListener("abort", () =>
          controller.error(new DOMException("aborted", "AbortError")),
        );
        rounds.push({
          send: (...events) =>
            events.forEach((e) =>
              controller.enqueue(encoder.encode(`data: ${JSON.stringify(e)}\n\n`)),
            ),
          end: () => controller.close(),
        });
      },
    });
    return new Response(stream, { status: 200 });
  });
});

afterEach(() => {
  fetchMock.mockRestore();
});

const SQL = "SELECT id, total\nFROM sales.orders\nWHERE total > 100";
const SQL_ANSWER = `Here it is:\n\n\`\`\`sql\n${SQL}\n\`\`\``;

async function type(text: string) {
  const box = await screen.findByPlaceholderText(/Ask me a question/);
  fireEvent.change(box, { target: { value: text } });
  fireEvent.keyDown(box, { key: "Enter" });
}

async function round(n: number): Promise<Round> {
  await waitFor(() => expect(rounds).toHaveLength(n));
  return rounds[n - 1];
}

async function ask(text: string): Promise<Round> {
  const before = rounds.length;
  if (screen.queryByTestId("chat-panel") === null) {
    fireEvent.click(screen.getByTestId("chat-panel-toggle"));
  }
  await type(text);
  return round(before + 1);
}

const idle = () => waitFor(() => expect(screen.queryByTestId("chat-panel-stop")).toBeNull());

async function answer(question: string, text: string) {
  const r = await ask(question);
  r.send({ type: "text", text });
  r.end();
  await idle();
}

/** The message rows, in order, by their text. */
const message = (text: string) =>
  screen.getAllByTestId("chat-message").find((m) => m.textContent?.includes(text))!;

/** The questions a request sent, in order. */
const asked = (body: Body) =>
  body.messages.filter((m) => m.role === "user").map((m) => JSON.stringify(m.content));

/** A SQL editor on screen: what an insert put in. */
const inserted: string[] = [];
function FakeSqlEditor() {
  useEditorInsert("/sql", (text) => inserted.push(text));
  return null;
}

function Where() {
  const location = useLocation();
  return (
    <span data-testid="where" data-state={JSON.stringify(location.state)}>
      {location.pathname}
    </span>
  );
}

describe("the queries an answer holds", () => {
  it("are the closed fences tagged with a query language, each as written", () => {
    const text = [
      "```sql",
      "SELECT 1",
      "```",
      "```",
      "mutation { deleteSource(id: 1) }",
      "```",
      "```cypher",
      "MATCH (n) RETURN n",
      "```",
      "```python",
      "print(1)",
      "```",
      "```sparql",
      "SELECT ?s WHERE { ?s ?p ?o }",
    ].join("\n");
    expect(queriesIn(text)).toEqual([
      { language: "sql", text: "SELECT 1" },
      { language: "cypher", text: "MATCH (n) RETURN n" },
    ]);
  });
});

describe("Polly's answer actions", () => {
  it("scenario: on the SQL page an answer with SQL offers Copy, Retry, Open in SQL editor and Insert at cursor; Insert puts it in and runs nothing", async () => {
    inserted.length = 0;
    render(
      <>
        <FakeSqlEditor />
        <ChatPanel />
      </>,
      { initialEntries: ["/sql"] },
    );
    await answer("Which orders are over 100?", SQL_ANSWER);
    const reply = message("Here it is");
    fireEvent.focus(reply);
    const bar = within(reply);
    expect(bar.getByTestId("chat-message-copy")).toBeInTheDocument();
    expect(bar.getByRole("button", { name: "Retry" })).toBeEnabled();
    expect(bar.getByRole("button", { name: "Open in SQL editor" })).toBeInTheDocument();
    const insert = bar.getByRole("button", { name: "Insert at cursor" });
    fireEvent.click(insert);
    expect(inserted).toEqual([SQL]);
    // Inserting sends nothing to Polly, and the page is not left.
    expect(rounds).toHaveLength(1);
  });

  it("the answer takes focus, which shows its bar (focus-within)", async () => {
    render(<ChatPanel />);
    await answer("Which orders are over 100?", SQL_ANSWER);
    const reply = message("Here it is");
    expect(reply.querySelector(".chat-message")).toHaveAttribute("tabindex", "0");
    const css = readFileSync(resolve(__dirname, "../components/hover-bar.css"), "utf8");
    expect(css).toMatch(/\.hover-bar-host:focus-within > \.hover-bar--row\s*\{\s*opacity: 1;/);
  });

  it("offers no Insert at cursor away from that language's editor", async () => {
    render(
      <>
        <FakeSqlEditor />
        <ChatPanel />
      </>,
      { initialEntries: ["/graph"] },
    );
    await answer("Which orders are over 100?", SQL_ANSWER);
    const bar = within(message("Here it is"));
    expect(bar.getByRole("button", { name: "Open in SQL editor" })).toBeInTheDocument();
    expect(bar.queryByRole("button", { name: "Insert at cursor" })).toBeNull();
  });

  it("Open in SQL editor hands the statement to the SQL page, held, not run", async () => {
    render(
      <>
        <Where />
        <ChatPanel />
      </>,
      { initialEntries: ["/tables"] },
    );
    await answer("Which orders are over 100?", SQL_ANSWER);
    fireEvent.click(
      within(message("Here it is")).getByRole("button", { name: "Open in SQL editor" }),
    );
    await waitFor(() => expect(screen.getByTestId("where")).toHaveTextContent("/sql"));
    expect(JSON.parse(screen.getByTestId("where").dataset.state!)).toEqual({
      sql: SQL,
      autoRun: false,
    });
  });

  it.each([
    ["cypher", "/graph", "MATCH (o:Order) RETURN o"],
    ["sparql", "/sparql", "SELECT ?o WHERE { ?o a :Order }"],
  ])("a %s query opens on %s held, not run", async (language, route, query) => {
    render(
      <>
        <Where />
        <ChatPanel />
      </>,
      { initialEntries: ["/tables"] },
    );
    await answer("Show orders", `Try:\n\n\`\`\`${language}\n${query}\n\`\`\``);
    const name = language === "cypher" ? "Open in Cypher editor" : "Open in SPARQL editor";
    fireEvent.click(within(message("Try:")).getByRole("button", { name }));
    await waitFor(() => expect(screen.getByTestId("where")).toHaveTextContent(route));
    expect(JSON.parse(screen.getByTestId("where").dataset.state!)).toEqual({
      query,
      hold: "answer",
    });
  });

  it("an untagged block offers no editor", async () => {
    render(<ChatPanel />);
    await answer("Change it", "I'll send:\n\n```\nmutation { x }\n```");
    expect(within(message("I'll send")).queryByTestId("chat-message-open-query")).toBeNull();
  });

  it("Retry asks the last question again; it is on the last answer only", async () => {
    render(<ChatPanel />);
    await answer("first question", "first answer");
    await answer("second question", "second answer");
    expect(within(message("first answer")).queryByRole("button", { name: "Retry" })).toBeNull();
    fireEvent.click(within(message("second answer")).getByRole("button", { name: "Retry" }));
    const r = await round(3);
    expect(asked(bodies[2]).at(-1)).toBe(JSON.stringify("second question"));
    r.end();
  });

  it("Edit and resend puts the last question back in the input; sending replaces that exchange", async () => {
    render(<ChatPanel />);
    await answer("first question", "first answer");
    await answer("secnd question", "second answer");
    expect(
      within(message("first question")).queryByRole("button", { name: "Edit and resend" }),
    ).toBeNull();
    fireEvent.click(
      within(message("secnd question")).getByRole("button", { name: "Edit and resend" }),
    );
    const box = screen.getByPlaceholderText(/Ask me a question/) as HTMLTextAreaElement;
    expect(box.value).toBe("secnd question");
    await waitFor(() => expect(box).toHaveFocus());
    await type("second question");
    const r = await round(3);
    // The request carries the first exchange and the edited question, not the one it replaced.
    expect(asked(bodies[2])).toEqual([
      JSON.stringify("first question"),
      JSON.stringify("second question"),
    ]);
    r.send({ type: "text", text: "the new answer" });
    r.end();
    await idle();
    const texts = screen.getAllByTestId("chat-message").map((m) => m.textContent);
    expect(texts.some((t) => t?.includes("secnd question"))).toBe(false);
    expect(texts.some((t) => t?.includes("second answer"))).toBe(false);
    expect(texts.at(-1)).toContain("the new answer");
  });

  it("a question sent after Edit is cleared from the input is a new exchange", async () => {
    render(<ChatPanel />);
    await answer("first question", "first answer");
    fireEvent.click(
      within(message("first question")).getByRole("button", { name: "Edit and resend" }),
    );
    const box = screen.getByPlaceholderText(/Ask me a question/);
    fireEvent.change(box, { target: { value: "" } });
    await type("another question");
    const r = await round(2);
    expect(asked(bodies[1])).toEqual([
      JSON.stringify("first question"),
      JSON.stringify("another question"),
    ]);
    r.end();
  });

  it("Retry and Edit and resend are disabled while Polly answers", async () => {
    render(<ChatPanel />);
    await answer("first question", "first answer");
    fireEvent.click(within(message("first answer")).getByRole("button", { name: "Retry" }));
    const r = await round(2);
    r.send({ type: "text", text: "a live answer" });
    await waitFor(() => expect(message("a live answer")).toBeTruthy());
    const questions = screen
      .getAllByTestId("chat-message")
      .filter((m) => m.textContent?.includes("first question"));
    const last = questions.at(-1)!;
    expect(within(last).getByRole("button", { name: "Edit and resend" })).toBeDisabled();
    expect(within(message("a live answer")).getByRole("button", { name: "Retry" })).toBeDisabled();
    r.end();
  });

  it("an agent's chat has none of them", async () => {
    const { ChatMessageList } = await import("../components/ChatMessageList");
    render(
      <ChatMessageList
        messages={[
          { role: "user", text: "q", asked: true },
          { role: "assistant", text: SQL_ANSWER },
        ]}
        busy={false}
        me={{ kind: "person", name: "Ada", picture: null }}
        answeredBy={{ kind: "polly" }}
      />,
    );
    expect(screen.queryByRole("button", { name: "Retry" })).toBeNull();
    expect(screen.queryByTestId("chat-message-open-query")).toBeNull();
  });

  it("an answer with several queries offers each behind the same buttons, in a menu", async () => {
    inserted.length = 0;
    render(
      <>
        <Where />
        <FakeSqlEditor />
        <ChatPanel />
      </>,
      { initialEntries: ["/sql"] },
    );
    await answer("Two ways", "First:\n\n```sql\nSELECT 1\n```\n\nOr:\n\n```sql\nSELECT 2\n```");
    const bar = within(message("First:"));
    fireEvent.click(bar.getByRole("button", { name: "Insert at cursor" }));
    const inserts = await screen.findAllByTestId("chat-message-insert-query-item");
    expect(inserts).toHaveLength(2);
    expect(inserts[1].closest("[data-polly]")).not.toBeNull();
    fireEvent.click(inserts[1]);
    expect(inserted).toEqual(["SELECT 2"]);
    fireEvent.click(bar.getByRole("button", { name: "Open a query in its editor" }));
    const opens = await screen.findAllByTestId("chat-message-open-query-item");
    expect(opens.map((o) => o.textContent)).toEqual([
      "Open in SQL editor: SELECT 1",
      "Open in SQL editor: SELECT 2",
    ]);
    fireEvent.click(opens[0]);
    await waitFor(() =>
      expect(JSON.parse(screen.getByTestId("where").dataset.state!)).toEqual({
        sql: "SELECT 1",
        autoRun: false,
      }),
    );
  });

  it("the reader's last question is what they asked, not their answer to a confirmation or a choice", async () => {
    const { ChatMessageList } = await import("../components/ChatMessageList");
    const messages: ChatMsg[] = [
      { role: "user", text: "register orders", asked: true },
      { role: "assistant", text: "Register orders?" },
      { role: "user", text: "Confirmed" },
      { role: "assistant", text: "Registered." },
    ];
    render(
      <ChatMessageList
        messages={messages}
        busy={false}
        me={{ kind: "person", name: "Ada", picture: null }}
        answeredBy={{ kind: "polly" }}
        actions={{ lastAsked: lastAskedIndex(messages), retry: vi.fn(), editLast: vi.fn() }}
      />,
    );
    expect(
      within(message("register orders")).getByRole("button", { name: "Edit and resend" }),
    ).toBeInTheDocument();
    expect(
      within(message("Confirmed")).queryByRole("button", { name: "Edit and resend" }),
    ).toBeNull();
    expect(
      within(message("Registered.")).getByRole("button", { name: "Retry" }),
    ).toBeInTheDocument();
    expect(within(message("Register orders?")).queryByRole("button", { name: "Retry" })).toBeNull();
  });
});
