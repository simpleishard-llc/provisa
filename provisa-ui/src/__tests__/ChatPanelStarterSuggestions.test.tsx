// Copyright (c) 2026 Kenneth Stott
// Canary: 9d3f6a21-7c48-4e05-b1a9-52e8c0d7f314
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2435: Polly's starter suggestions fit the page. They are chosen from what read_screen
// (REQ-2115) reads: a result grid on screen puts "Filter or sort these results" first, a query
// editor holding text adds "Explain this query", a list page adds a question about that list, and
// the general list fills the rest. At most six, numbered so typing the number sends one (REQ-1806).

import { describe, it, expect, vi, beforeEach } from "vitest";
import { render, screen, waitFor, fireEvent } from "../test-utils/render";
import { ChatPanel } from "../components/ChatPanel";
import { ResultsGrid } from "../pages/sql/ResultsGrid";
import { useResultsGrid } from "../pages/sql/useResultsGrid";
import { useScreenEditor } from "../mcp/screenState";

vi.mock("../context/AuthContext", () => ({
  useAuth: () => ({
    capabilities: ["chat", "query_development"],
    role: { id: "analyst" },
    selectedRoles: [{ id: "analyst" }],
  }),
}));

vi.mock("../api/mcpChat", () => ({
  fetchMcpChatStatus: async () => ({ configured: true, reason: "" }),
}));

const GENERAL = [
  "Why are you named Polly?",
  "What page am I on?",
  "What data sources are registered?",
  "Find me inflation data",
  "Profile the orders table",
  "Give the customers table fake names for test data",
];

const ROWS = [
  { name: "widget", price: 3 },
  { name: "gadget", price: 5 },
];

function Grid() {
  const grid = useResultsGrid(ROWS, ["name", "price"]);
  return <ResultsGrid grid={grid} totalRowCount={ROWS.length} />;
}

function Editor({ text }: { text: string }) {
  useScreenEditor("/sql", { language: "sql", text, tab: "Query 1" });
  return null;
}

function sseResponse(events: Record<string, unknown>[]): Response {
  const body = events.map((e) => `data: ${JSON.stringify(e)}\n\n`).join("");
  return new Response(body, { status: 200 });
}

async function openPolly(): Promise<string[]> {
  fireEvent.click(screen.getByTestId("chat-panel-toggle"));
  const list = await screen.findByTestId("chat-panel-suggestions");
  return [...list.querySelectorAll("button")].map((b) => b.textContent ?? "");
}

function shown(items: string[]): string[] {
  return items.map((q, i) => `${i + 1}. ${q}`);
}

beforeEach(() => {
  vi.restoreAllMocks();
});

describe("ChatPanel starter suggestions fit the page (REQ-2435)", () => {
  it("scenario: on the SQL page with a result grid, the first suggestion is Filter or sort these results, and typing 1 sends it", async () => {
    const fetchMock = vi
      .spyOn(globalThis, "fetch")
      .mockResolvedValue(sseResponse([{ type: "text", text: "ok" }, { type: "done" }]));
    render(
      <>
        <Grid />
        <ChatPanel />
      </>,
      { initialEntries: ["/sql"] },
    );
    const items = await openPolly();
    expect(items[0]).toBe("1. Filter or sort these results");

    const textarea = screen.getByPlaceholderText(/Ask me a question/);
    fireEvent.change(textarea, { target: { value: "1" } });
    fireEvent.keyDown(textarea, { key: "Enter" });
    await waitFor(() => expect(fetchMock).toHaveBeenCalled());
    const [, init] = fetchMock.mock.calls[0];
    const sent = JSON.parse((init as RequestInit).body as string);
    expect(sent.messages[0].content).toBe("Filter or sort these results");
  });

  it("with a grid and an editor holding text: Filter or sort these results, then Explain this query, then the general list, six in all", async () => {
    render(
      <>
        <Editor text="SELECT * FROM orders" />
        <Grid />
        <ChatPanel />
      </>,
      { initialEntries: ["/sql"] },
    );
    expect(await openPolly()).toEqual(
      shown(["Filter or sort these results", "Explain this query", ...GENERAL.slice(0, 4)]),
    );
  });

  it("an editor holding text, no grid: Explain this query first", async () => {
    render(
      <>
        <Editor text="SELECT 1" />
        <ChatPanel />
      </>,
      { initialEntries: ["/sql"] },
    );
    expect(await openPolly()).toEqual(shown(["Explain this query", ...GENERAL.slice(0, 5)]));
  });

  it("an empty editor adds nothing: the general list", async () => {
    render(
      <>
        <Editor text={"  \n"} />
        <ChatPanel />
      </>,
      { initialEntries: ["/sql"] },
    );
    expect(await openPolly()).toEqual(shown(GENERAL));
  });

  it("an editor of another route is not the one on screen", async () => {
    render(
      <>
        <Editor text="SELECT 1" />
        <ChatPanel />
      </>,
      { initialEntries: ["/sources"] },
    );
    const items = await openPolly();
    expect(items).not.toContain("1. Explain this query");
    expect(items).not.toContain("2. Explain this query");
  });

  it("on a list page: a question about that list first", async () => {
    render(<ChatPanel />, { initialEntries: ["/sources"] });
    expect(await openPolly()).toEqual(
      shown(["Which sources need attention?", ...GENERAL.slice(0, 5)]),
    );
  });

  it("elsewhere: the general list, unchanged", async () => {
    render(<ChatPanel />, { initialEntries: ["/"] });
    expect(await openPolly()).toEqual(shown(GENERAL));
  });

  it("a grid that appears while Polly is open moves its suggestion to the top", async () => {
    function Page({ grid }: { grid: boolean }) {
      return (
        <>
          {grid && <Grid />}
          <ChatPanel />
        </>
      );
    }
    const { rerender } = render(<Page grid={false} />, { initialEntries: ["/sql"] });
    expect((await openPolly())[0]).toBe("1. Why are you named Polly?");
    rerender(<Page grid />);
    await waitFor(() =>
      expect(screen.getByText("1. Filter or sort these results")).toBeInTheDocument(),
    );
    rerender(<Page grid={false} />);
    await waitFor(() =>
      expect(screen.queryByText("1. Filter or sort these results")).not.toBeInTheDocument(),
    );
  });
});
