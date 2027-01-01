// Copyright (c) 2026 Kenneth Stott
// Canary: 8e4b1d63-2f7a-4c95-b3d8-6a0e9c2f7b14
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2432: Polly hints, a sparkle and not a toast. Scenario: a reader on the SQL page with Polly
// configured and closed sets the price filter and then the sort by hand on one result; the Polly
// button sparkles once; focusing it shows and announces "Polly can filter and sort these results
// for you"; the same on another result in the session shows no second sparkle; with reduced motion
// a still dot shows instead; with Polly hints turned off nothing shows.

import { beforeEach, describe, expect, it, vi } from "vitest";
import { useState } from "react";
import { act, fireEvent, render, screen, waitFor } from "../test-utils/render";
import { ChatPanel } from "../components/ChatPanel";
import { ResultsGrid } from "../pages/sql/ResultsGrid";
import { useResultsGrid } from "../pages/sql/useResultsGrid";
import {
  POLLY_HINT_TRIGGERS,
  askedInPlainEnglish,
  questionSimilarity,
  resetPollyHintsForTest,
  setPollyHintsOff,
} from "../context/pollyHints";
import { runUiActions } from "../mcp/uiActions";
import { UserProfileModal } from "../components/UserProfileModal";
import { usePolly } from "../context/pollyState";
import { useNavigate } from "react-router-dom";
import { getStored, setStored } from "../lib/browserStorage";
import { clearSessionState } from "../lib/session";
import { POLLY_HINTS_SHOWN_KEY } from "../lib/pollyHintKeys";

vi.mock("../context/AuthContext", () => ({
  useAuth: () => ({
    role: { id: "analyst" },
    selectedRoles: [{ id: "analyst" }],
    displayName: "Ada",
    email: "ada@example.com",
    userId: "ada",
    givenName: "Ada",
    familyName: "L",
    devMode: true,
    availableRoles: [],
    assignments: [],
    capabilities: [],
    orgMemberships: [],
    activeOrgId: "acme",
    refresh: vi.fn(),
  }),
}));

const fetchMcpChatStatus = vi.fn();
vi.mock("../api/mcpChat", () => ({
  fetchMcpChatStatus: () => fetchMcpChatStatus(),
}));

const motion = vi.hoisted(() => ({ reduced: false }));
vi.mock("@mantine/hooks", async (importOriginal) => {
  const real = await importOriginal<typeof import("@mantine/hooks")>();
  return { ...real, useReducedMotion: () => motion.reduced };
});

const ROWS_A = [
  { pet: "Rex", price: 1500 },
  { pet: "Tom", price: 800 },
];
const ROWS_B = [
  { pet: "Kit", price: 2500 },
  { pet: "Bo", price: 300 },
];
const COLS = ["pet", "price"];
const TYPES = { pet: "varchar", price: "decimal(10,2)" };

/** The SQL page's results grid beside Polly's launcher; `next` runs another statement. */
function SqlPageLike({ partial = false }: { partial?: boolean }) {
  const [rows, setRows] = useState(ROWS_A);
  const grid = useResultsGrid(rows, COLS, undefined, undefined, TYPES);
  return (
    <>
      <button type="button" data-testid="next-result" onClick={() => setRows(ROWS_B)}>
        next
      </button>
      <ResultsGrid grid={grid} totalRowCount={rows.length} rowsPartial={partial} />
      <ChatPanel />
    </>
  );
}

const TIP = "Polly can filter and sort these results for you.";

async function filterPriceThenSort() {
  const box = screen.getByTestId("results-filter-price");
  await act(async () => {
    fireEvent.change(box, { target: { value: "1" } });
    fireEvent.change(box, { target: { value: "10" } });
    fireEvent.change(box, { target: { value: "100" } });
  });
  await act(async () => {
    fireEvent.click(screen.getByTestId("results-sort-price"));
  });
}

const mark = () => screen.queryByTestId("polly-hint-mark");

beforeEach(() => {
  localStorage.clear();
  sessionStorage.clear();
  resetPollyHintsForTest();
  motion.reduced = false;
  fetchMcpChatStatus.mockReset();
  fetchMcpChatStatus.mockResolvedValue({ configured: true, reason: "" });
});

describe("Polly hints (REQ-2432)", () => {
  it("every trigger is named in the one list", () => {
    expect(POLLY_HINT_TRIGGERS.map((t) => t.id)).toEqual([
      "reshape-by-hand",
      "filter-sample",
      "ask-again",
    ]);
  });

  it("a filter and then a sort by hand sparkle once, show and announce the hint, once per session", async () => {
    render(<SqlPageLike />);
    expect(mark()).toBeNull();
    expect(screen.getByTestId("polly-hint-announce").textContent).toBe("");

    await filterPriceThenSort();
    await waitFor(() => expect(mark()).not.toBeNull());
    expect(mark()!.getAttribute("data-hint")).toBe("reshape-by-hand");
    expect(mark()!.getAttribute("data-still")).toBe("false");
    // Announced once through the polite live region.
    const region = screen.getByTestId("polly-hint-announce");
    expect(region.getAttribute("aria-live")).toBe("polite");
    expect(region.textContent).toBe(TIP);
    // Hovering the button shows the hint as its tooltip (a keyboard focus does too: the Tip opens
    // on :focus-visible, which jsdom does not match; the render at 1280 and 1900 shows it).
    await act(async () => {
      fireEvent.mouseOver(screen.getByTestId("chat-panel-toggle"));
    });
    expect(await screen.findByRole("tooltip")).toHaveTextContent(TIP);
    // No toast is used.
    expect(document.querySelector(".mantine-Notification-root")).toBeNull();

    // The same on another result in the session: no second sparkle.
    await act(async () => {
      fireEvent.click(screen.getByTestId("chat-panel-toggle"));
    });
    await screen.findByTestId("chat-panel");
    await act(async () => {
      fireEvent.click(screen.getByTestId("chat-panel-close"));
    });
    expect(mark()).toBeNull();
    await act(async () => {
      fireEvent.click(screen.getByTestId("next-result"));
    });
    await filterPriceThenSort();
    await new Promise((r) => setTimeout(r, 20));
    expect(mark()).toBeNull();
  });

  it("typing into one filter is one act, not several", async () => {
    render(<SqlPageLike />);
    const box = screen.getByTestId("results-filter-price");
    await act(async () => {
      fireEvent.change(box, { target: { value: "1" } });
      fireEvent.change(box, { target: { value: "12" } });
      fireEvent.change(box, { target: { value: "123" } });
    });
    await new Promise((r) => setTimeout(r, 20));
    expect(mark()).toBeNull();
    expect(fetchMcpChatStatus).not.toHaveBeenCalled();
  });

  it("with reduced motion a still dot shows instead of the sparkle", async () => {
    motion.reduced = true;
    render(<SqlPageLike />);
    await filterPriceThenSort();
    await waitFor(() => expect(mark()).not.toBeNull());
    expect(mark()!.getAttribute("data-still")).toBe("true");
    expect(mark()!.className).toContain("polly-hint-dot");
    expect(mark()!.querySelector("svg")).toBeNull();
  });

  it("with Polly hints turned off nothing shows", async () => {
    setPollyHintsOff(true);
    render(<SqlPageLike />);
    await filterPriceThenSort();
    await new Promise((r) => setTimeout(r, 20));
    expect(mark()).toBeNull();
    expect(screen.getByTestId("polly-hint-announce").textContent).toBe("");
  });

  it("never when her model is not configured", async () => {
    fetchMcpChatStatus.mockResolvedValue({ configured: false, reason: "no vendor" });
    render(<SqlPageLike />);
    await filterPriceThenSort();
    await waitFor(() => expect(fetchMcpChatStatus).toHaveBeenCalled());
    await new Promise((r) => setTimeout(r, 20));
    expect(mark()).toBeNull();
  });

  it("never while Polly is open", async () => {
    render(<SqlPageLike />);
    await act(async () => {
      fireEvent.click(screen.getByTestId("chat-panel-toggle"));
    });
    await screen.findByTestId("chat-panel");
    await filterPriceThenSort();
    await act(async () => {
      fireEvent.click(screen.getByTestId("chat-panel-close"));
    });
    await new Promise((r) => setTimeout(r, 20));
    expect(mark()).toBeNull();
  });

  it("presses made by Polly's or the tour's steps are not the reader's own", async () => {
    render(<SqlPageLike />);
    await act(async () => {
      await runUiActions(
        [
          { do: "press", target: { testId: "results-sort-price" } },
          { do: "press", target: { testId: "results-sort-pet" } },
        ],
        { confirm: async () => true, paceMs: 0, waitMs: 200 },
      );
    });
    await new Promise((r) => setTimeout(r, 20));
    expect(mark()).toBeNull();
  });

  it("the first filter on a sample or partial result offers the sample hint", async () => {
    render(<SqlPageLike partial />);
    const box = screen.getByTestId("results-filter-price");
    await act(async () => {
      fireEvent.change(box, { target: { value: "5" } });
    });
    await waitFor(() => expect(mark()?.getAttribute("data-hint")).toBe("filter-sample"));
  });

  it("choosing the button opens Polly with the request offered first, not sent", async () => {
    const fetchSpy = vi.spyOn(globalThis, "fetch");
    render(<SqlPageLike />);
    await filterPriceThenSort();
    await waitFor(() => expect(mark()).not.toBeNull());
    await act(async () => {
      fireEvent.click(screen.getByTestId("chat-panel-toggle"));
    });
    const list = await screen.findByTestId("chat-panel-suggestions");
    const first = list.querySelectorAll("button")[0];
    expect(first.getAttribute("data-offered")).toBe("true");
    expect(first).toHaveTextContent("Filter and sort these results for me.");
    expect(screen.queryByTestId("polly-hint-mark")).toBeNull();
    // Nothing was sent to her: the input is empty and no chat request went out.
    expect((screen.getByPlaceholderText(/Ask me a question/) as HTMLTextAreaElement).value).toBe(
      "",
    );
    expect(fetchSpy.mock.calls.some(([u]) => String(u).includes("/chat"))).toBe(false);
    fetchSpy.mockRestore();
  });

  it("in a conversation already under way the request is offered under it", async () => {
    function WithExchange() {
      const { showExchange } = usePolly();
      return (
        <button
          type="button"
          data-testid="show-exchange"
          onClick={() => showExchange({ question: "Hi", answer: "Hello" })}
        >
          show
        </button>
      );
    }
    render(
      <>
        <WithExchange />
        <SqlPageLike />
      </>,
    );
    await act(async () => {
      fireEvent.click(screen.getByTestId("show-exchange"));
    });
    await screen.findByTestId("chat-panel");
    await act(async () => {
      fireEvent.click(screen.getByTestId("chat-panel-close"));
    });
    await filterPriceThenSort();
    await waitFor(() => expect(mark()).not.toBeNull());
    await act(async () => {
      fireEvent.click(screen.getByTestId("chat-panel-toggle"));
    });
    expect(await screen.findByTestId("chat-panel-offered")).toHaveTextContent(
      "Filter and sort these results for me.",
    );
    expect(screen.queryByTestId("chat-panel-suggestions")).toBeNull();
  });

  it("a similar question asked again on Ask offers the ask hint", async () => {
    render(<ChatPanel />);
    act(() => askedInPlainEnglish("Which pets cost more than 1000?"));
    await new Promise((r) => setTimeout(r, 20));
    expect(mark()).toBeNull();
    act(() => askedInPlainEnglish("which pets cost more than 2000"));
    await waitFor(() => expect(mark()?.getAttribute("data-hint")).toBe("ask-again"));
    expect(screen.getByTestId("polly-hint-announce").textContent).toBe(
      "Polly can work out this question with you, step by step.",
    );
  });

  it("question similarity works without spaces between words", () => {
    expect(
      questionSimilarity("売上の合計を地域ごとに", "売上の合計を地域別に"),
    ).toBeGreaterThanOrEqual(0.6);
    expect(
      questionSimilarity("How many orders shipped?", "List every customer in Ohio"),
    ).toBeLessThan(0.6);
  });

  it("the setting is shown with the person's preferences and turns hints off", async () => {
    render(<UserProfileModal onClose={() => {}} />);
    const toggle = (await screen.findByTestId("pref-polly-hints")) as HTMLInputElement;
    expect(toggle.checked).toBe(true);
    await act(async () => {
      fireEvent.click(toggle);
    });
    expect(toggle.checked).toBe(false);
    render(<SqlPageLike />);
    await filterPriceThenSort();
    await new Promise((r) => setTimeout(r, 20));
    expect(mark()).toBeNull();
  });

  it("an offer still waiting on the status check when the reader leaves the page shows nothing", async () => {
    let answer: (v: { configured: boolean; reason: string }) => void = () => {};
    fetchMcpChatStatus.mockReturnValue(new Promise((r) => (answer = r)));
    function Leave() {
      const navigate = useNavigate();
      return (
        <button type="button" data-testid="leave" onClick={() => navigate("/elsewhere")}>
          leave
        </button>
      );
    }
    render(
      <>
        <Leave />
        <SqlPageLike />
      </>,
    );
    await filterPriceThenSort();
    await waitFor(() => expect(fetchMcpChatStatus).toHaveBeenCalled());
    await act(async () => {
      fireEvent.click(screen.getByTestId("leave"));
    });
    await act(async () => {
      answer({ configured: true, reason: "" });
    });
    await new Promise((r) => setTimeout(r, 20));
    expect(mark()).toBeNull();
    // Not shown, so not used up: the hint can still show this session.
    expect(getStored(POLLY_HINTS_SHOWN_KEY, { global: true, session: true })).toBeNull();
  });

  it("sign-out forgets the hints shown, so the next person in the tab gets them", async () => {
    render(<SqlPageLike />);
    await filterPriceThenSort();
    await waitFor(() => expect(mark()).not.toBeNull());
    expect(getStored(POLLY_HINTS_SHOWN_KEY, { global: true, session: true })).not.toBeNull();
    act(() => clearSessionState());
    expect(getStored(POLLY_HINTS_SHOWN_KEY, { global: true, session: true })).toBeNull();
    expect(getStored("provisa.pollyHints.asked", { global: true, session: true })).toBeNull();
  });

  it("a server-paged grid counts acts across the refetch each one makes", async () => {
    function ServerPaged() {
      const [rows, setRows] = useState(ROWS_A);
      const grid = useResultsGrid(rows, COLS, "table:pets", { hasMore: false }, TYPES);
      return (
        <>
          <button type="button" data-testid="refetch" onClick={() => setRows(ROWS_B)}>
            refetch
          </button>
          <ResultsGrid grid={grid} totalRowCount={rows.length} />
          <ChatPanel />
        </>
      );
    }
    render(<ServerPaged />);
    await act(async () => {
      fireEvent.change(screen.getByTestId("results-filter-price"), { target: { value: "100" } });
    });
    await act(async () => {
      fireEvent.click(screen.getByTestId("refetch"));
    });
    await act(async () => {
      fireEvent.click(screen.getByTestId("results-sort-price"));
    });
    await waitFor(() => expect(mark()?.getAttribute("data-hint")).toBe("reshape-by-hand"));
  });

  it("filters and sorts restored from the reader's last visit are not acts", async () => {
    setStored(
      "provisa.grid.restored",
      JSON.stringify({
        sorts: [{ col: "price", dir: "asc" }],
        columnFilters: { text: { price: "100" }, specs: {} },
      }),
    );
    function Restored() {
      const grid = useResultsGrid(ROWS_A, COLS, "restored", undefined, TYPES);
      return (
        <>
          <ResultsGrid grid={grid} totalRowCount={ROWS_A.length} />
          <ChatPanel />
        </>
      );
    }
    render(<Restored />);
    expect(screen.getByTestId("results-filter-price")).toHaveValue("100");
    await new Promise((r) => setTimeout(r, 20));
    expect(fetchMcpChatStatus).not.toHaveBeenCalled();
    expect(mark()).toBeNull();
  });
});
