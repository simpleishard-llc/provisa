// Copyright (c) 2026 Kenneth Stott
// Canary: 8c3e5a19-6d4f-4b72-9a15-2c7e1f8b6d40
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

import { RefusedChanges } from "../mcp/refusedChanges";
import { describe, it, expect, vi, afterEach } from "vitest";
import { act, renderHook, waitFor } from "@testing-library/react";
import { useMcpChat } from "../hooks/useMcpChat";
import { ENV_STORAGE_KEY } from "../lib/authFetch";
import { removeStored, setStored } from "../lib/browserStorage";

// REQ-1800: the frontend sends its own current route with every chat turn, so the assistant can
// answer "what page am I on" from the request body instead of a tool round-trip.

function sseResponse(events: Record<string, unknown>[]): Response {
  const body = events.map((e) => `data: ${JSON.stringify(e)}\n\n`).join("");
  return new Response(body, { status: 200 });
}

afterEach(() => {
  vi.restoreAllMocks();
});

describe("useMcpChat current_route", () => {
  it("includes the given current_route in the POST body", async () => {
    const fetchMock = vi
      .spyOn(globalThis, "fetch")
      .mockResolvedValue(sseResponse([{ type: "text", text: "hi" }, { type: "done" }]));

    const { result } = renderHook(() =>
      useMcpChat(
        "analyst",
        {
          navigate: vi.fn(),
          runMutation: vi.fn(),
          runAdminMutation: vi.fn(),
          chooseFile: vi.fn(),
          refusals: new RefusedChanges(),
          refusedBefore: String,
          changed: vi.fn(),
          refuse: () => null,
        },
        "/admin/ai-models",
      ),
    );

    await act(async () => {
      await result.current.send("what page am i on");
    });

    await waitFor(() => expect(fetchMock).toHaveBeenCalled());
    const [, init] = fetchMock.mock.calls[0];
    const sentBody = JSON.parse((init as RequestInit).body as string);
    expect(sentBody.current_route).toBe("/admin/ai-models");
  });

  it("sends current_route as undefined when none is given", async () => {
    const fetchMock = vi
      .spyOn(globalThis, "fetch")
      .mockResolvedValue(sseResponse([{ type: "text", text: "hi" }, { type: "done" }]));

    const { result } = renderHook(() =>
      useMcpChat("analyst", {
        navigate: vi.fn(),
        runMutation: vi.fn(),
        runAdminMutation: vi.fn(),
        chooseFile: vi.fn(),
        refusals: new RefusedChanges(),
        refusedBefore: String,
        changed: vi.fn(),
        refuse: () => null,
      }),
    );

    await act(async () => {
      await result.current.send("hi");
    });

    await waitFor(() => expect(fetchMock).toHaveBeenCalled());
    const [, init] = fetchMock.mock.calls[0];
    const sentBody = JSON.parse((init as RequestInit).body as string);
    expect(sentBody.current_route).toBeUndefined();
  });
});

describe("useMcpChat streaming text accumulation", () => {
  // REQ-1842: reproduced live — the assistant bubble froze on the FIRST streamed chunk while the
  // server kept delivering dozens more real, distinct chunks underneath. Root cause: the second
  // arm of beginAssistantTurn's setMessages replaced the tracked placeholder object with a BRAND
  // NEW one (`next[idx] = {...}`), so every subsequent chunk's `prev.indexOf(placeholder)` looked
  // for an object no longer in the array and silently no-opped forever, after applying exactly
  // one chunk successfully.
  it("keeps applying every chunk of a multi-chunk streamed reply, not just the first", async () => {
    vi.spyOn(globalThis, "fetch").mockResolvedValue(
      sseResponse([
        { type: "text", text: "Let" },
        { type: "text", text: " me find" },
        { type: "text", text: " the answer" },
        { type: "text", text: "." },
        { type: "done" },
      ]),
    );

    const { result } = renderHook(() =>
      useMcpChat("analyst", {
        navigate: vi.fn(),
        runMutation: vi.fn(),
        runAdminMutation: vi.fn(),
        chooseFile: vi.fn(),
        refusals: new RefusedChanges(),
        refusedBefore: String,
        changed: vi.fn(),
        refuse: () => null,
      }),
    );

    await act(async () => {
      await result.current.send("find something");
    });

    await waitFor(() => {
      const assistant = result.current.messages.find((m) => m.role === "assistant");
      expect(assistant?.text).toBe("Let me find the answer.");
    });
  });
});

// REQ-2470: lookups run together, so two calls of one tool may be running when one ends.
describe("useMcpChat tool strip", () => {
  const chat = (navigate: () => void = vi.fn()) =>
    renderHook(() =>
      useMcpChat("analyst", {
        navigate,
        runMutation: vi.fn(),
        runAdminMutation: vi.fn(),
        chooseFile: vi.fn(),
        refusals: new RefusedChanges(),
        refusedBefore: String,
        changed: vi.fn(),
        refuse: () => null,
      }),
    );
  const sent = (sql: string, id: string) => ({
    type: "tool_use",
    id,
    name: "run_sql",
    input: { sql },
  });
  const ended = (id: string, is_error: boolean) => ({
    type: "tool_result",
    id,
    name: "run_sql",
    is_error,
  });

  it("marks the first of two calls of one tool when the first fails", async () => {
    vi.spyOn(globalThis, "fetch").mockResolvedValue(
      sseResponse([sent("SELECT nope", "q1"), sent("SELECT 1", "q2"), ended("q1", true)]),
    );
    const { result } = chat();
    await act(async () => {
      await result.current.send("compare them");
    });
    expect(result.current.tools).toEqual([
      {
        id: "q1",
        name: "run_sql",
        input: { sql: "SELECT nope" },
        running: false,
        error: true,
        client: false,
      },
      { id: "q2", name: "run_sql", input: { sql: "SELECT 1" }, running: true, client: false },
    ]);
  });

  it("ends each of two calls the browser runs as its own", async () => {
    const calls = ["/sources", "/domains"].map((route, i) => ({
      type: "tool_use",
      id: `n${i + 1}`,
      name: "navigate",
      input: { route },
    }));
    vi.spyOn(globalThis, "fetch")
      .mockResolvedValueOnce(
        sseResponse([
          ...calls.map((c) => ({ ...c, client: true })),
          {
            type: "awaiting_client_tools",
            assistant_content: calls,
            server_tool_results: [],
            pending: calls.map(({ id, name, input }) => ({ id, name, input })),
          },
          { type: "done" },
        ]),
      )
      .mockResolvedValueOnce(sseResponse([{ type: "text", text: "Done." }, { type: "done" }]));
    const navigate = vi.fn().mockImplementationOnce(() => {
      throw new Error("the page could not be opened");
    });
    const { result } = chat(navigate);
    await act(async () => {
      await result.current.send("open them");
    });
    expect(result.current.tools.map(({ id, running, error }) => ({ id, running, error }))).toEqual([
      { id: "n1", running: false, error: true },
      { id: "n2", running: false, error: false },
    ]);
  });
});

// Anthropic refuses a message with empty content, and OpenAI-wire endpoints may. A round that only
// calls tools has no text: the next question resends the round's calls and their results instead.
describe("useMcpChat history", () => {
  type Turn = { role: string; content: unknown };

  const blank = (turn: Turn) =>
    typeof turn.content === "string"
      ? !turn.content.trim()
      : (turn.content as { type: string; text?: string }[]).length === 0 ||
        (turn.content as { type: string; text?: string }[]).some(
          (b) => b.type === "text" && !b.text?.trim(),
        );

  /** Answers each POST with the next of `replies`; returns the messages each POST sent. */
  function answering(...replies: (() => Response | Promise<Response>)[]): Turn[][] {
    const posted: Turn[][] = [];
    vi.spyOn(globalThis, "fetch").mockImplementation(async (_url, init) => {
      posted.push(JSON.parse((init as RequestInit).body as string).messages);
      return replies[posted.length - 1]();
    });
    return posted;
  }

  const chat = (navigate: () => void = vi.fn()) =>
    renderHook(
      ({ role }) =>
        useMcpChat(role, {
          navigate,
          runMutation: vi.fn(),
          runAdminMutation: vi.fn(),
          chooseFile: vi.fn(),
          refusals: new RefusedChanges(),
          refusedBefore: String,
          changed: vi.fn(),
          refuse: () => null,
        }),
      { initialProps: { role: "analyst" } },
    );

  const searched = [
    {
      role: "assistant",
      content: [{ type: "tool_use", id: "s1", name: "search_catalog", input: { query: "orders" } }],
    },
    {
      role: "user",
      content: [{ type: "tool_result", tool_use_id: "s1", content: "[]", is_error: false }],
    },
  ];
  const opened = { type: "tool_use", id: "n1", name: "navigate", input: { route: "/sources" } };
  const paused = () =>
    sseResponse([
      { ...opened, client: true },
      {
        type: "awaiting_client_tools",
        assistant_content: [opened],
        server_tool_results: [],
        pending: [{ id: "n1", name: "navigate", input: opened.input }],
        prior_messages: searched,
      },
      { type: "done" },
    ]);
  const says = (text: string) => () => sseResponse([{ type: "text", text }, { type: "done" }]);

  it("resends a tool-only round as its calls and results, never as empty content", async () => {
    const posted = answering(paused, says("Sources is open."), says("You are welcome."));
    const { result } = chat();
    await act(async () => {
      await result.current.send("open the sources page");
    });
    await act(async () => {
      await result.current.send("thanks");
    });

    const [, resumed, next] = posted;
    expect(next.filter(blank)).toEqual([]);
    // What the turn did is resent exactly as it was resumed with, then its answer.
    expect(next).toEqual([
      ...resumed,
      { role: "assistant", content: "Sources is open." },
      { role: "user", content: "thanks" },
    ]);
    expect(resumed.slice(1, 3)).toEqual(searched);
    expect(resumed[3]).toEqual({ role: "assistant", content: [opened] });
    expect(resumed[4].content).toMatchObject([{ type: "tool_result", tool_use_id: "n1" }]);
  });

  // https://github.com/simpleishard-llc/provisa/issues/471
  it("resends what the server ran for an answer that never waited for the browser", async () => {
    const answered = () =>
      sseResponse([
        { type: "text", text: "No orders." },
        { type: "done", prior_messages: searched },
      ]);
    const posted = answering(answered, says("Yes, one search."));
    const { result } = chat();
    await act(async () => {
      await result.current.send("find orders");
    });
    await act(async () => {
      await result.current.send("did you search?");
    });
    expect(posted[1]).toEqual([
      { role: "user", content: "find orders" },
      ...searched,
      { role: "assistant", content: "No orders." },
      { role: "user", content: "did you search?" },
    ]);
  });

  it("keeps what a turn did when the turn fails after its tool round", async () => {
    const posted = answering(
      paused,
      () => sseResponse([{ type: "error", error: "overloaded" }, { type: "done" }]),
      says("Sources."),
    );
    const { result } = chat();
    await act(async () => {
      await result.current.send("open the sources page");
    });
    await act(async () => {
      await result.current.send("what did you open?");
    });
    expect(posted[2]).toEqual([...posted[1], { role: "user", content: "what did you open?" }]);
  });

  it("sends no turn for a reply that failed before saying or doing anything", async () => {
    const posted = answering(
      () => sseResponse([{ type: "error", error: "overloaded" }, { type: "done" }]),
      says("Hello."),
    );
    const { result } = chat();
    await act(async () => {
      await result.current.send("hi");
    });
    await act(async () => {
      await result.current.send("hello?");
    });
    expect(posted[1]).toEqual([
      { role: "user", content: "hi" },
      { role: "user", content: "hello?" },
    ]);
  });

  // What was read as one role, organization or environment is not the next one's to be sent.
  const ORG = "provisa_org";
  const store = (key: string, value: string) => setStored(key, value, { global: true });
  afterEach(() => {
    removeStored(ORG, { global: true });
    removeStored(ENV_STORAGE_KEY, { global: true });
  });

  it.each([
    ["role", "analyst", "steward"],
    ["organization", "acme", "globex"],
    ["environment", "prod", "dev"],
  ])("leaves out tool rounds read before the %s changed", async (what, from, to) => {
    if (what === "organization") store(ORG, from);
    const posted = answering(
      paused,
      says("Sources is open."),
      says("Welcome."),
      paused,
      says("Opened again."),
      says("Bye."),
    );
    const { result, rerender } = chat();
    const ask = (text: string) => act(async () => result.current.send(text));
    await ask("open the sources page");
    if (what === "role") rerender({ role: to });
    else store(what === "organization" ? ORG : ENV_STORAGE_KEY, to);
    await ask("thanks");

    const changed = posted[2];
    expect(changed.slice(0, 2)).toEqual([
      { role: "user", content: "open the sources page" },
      { role: "assistant", content: "Sources is open." },
    ]);
    expect(changed).toHaveLength(3);
    const [line, blankLine, question] = (changed[2].content as string).split("\n");
    expect(line).toContain(`${what} changed from "${from}" to "${to}"`);
    expect([blankLine, question]).toEqual(["", "thanks"]);
    // The person sees what they wrote, and everything said before.
    expect(result.current.messages.map((m) => m.text).filter(Boolean)).toEqual([
      "open the sources page",
      "Sources is open.",
      "thanks",
      "Welcome.",
    ]);

    // Rounds read since the change are kept; the change is told once, where it happened.
    await ask("open it again");
    await ask("bye");
    const later = posted[5];
    expect(later.slice(0, 3)).toEqual(changed);
    expect(later.slice(0, posted[4].length)).toEqual(posted[4]);
    expect(JSON.stringify(later).match(/changed from/g)).toHaveLength(1);
    expect(later.filter((turn) => typeof turn.content !== "string")).toHaveLength(4);
  });

  it("leaves a round out of its own turn when the environment changes while it waits", async () => {
    const posted = answering(paused, says("Sources is open."), says("Welcome."));
    const { result } = chat(() => store(ENV_STORAGE_KEY, "dev"));
    await act(async () => result.current.send("open the sources page"));
    expect(posted[1]).toEqual([
      { role: "user", content: "open the sources page" },
      {
        role: "user",
        content: expect.stringContaining('environment changed from "prod" to "dev"'),
      },
    ]);
    await act(async () => result.current.send("thanks"));
    expect(posted[2]).toEqual([
      ...posted[1],
      { role: "assistant", content: "Sources is open." },
      { role: "user", content: "thanks" },
    ]);
  });
});
