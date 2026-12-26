// Copyright (c) 2026 Kenneth Stott
// Canary: 24c26a9d-e968-45b0-90cf-4abbf35d518d
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-1795 (amended 2026-12-19): Polly's working mark (the three dots shown while she answers) is
// animated, the dots pulsing in turn, and stops when her answer starts; it honours reduced motion
// with a still mark.

import { describe, it, expect, vi } from "vitest";
import { readFileSync } from "node:fs";
import { resolve } from "node:path";
import { render, screen, within } from "../test-utils/render";
import { ChatMessageList } from "../components/ChatMessageList";
import type { ChatMsg } from "../hooks/useMcpChat";
import type { ChatAuthor } from "../components/chatAuthor";

// REQ-2469: a person whose rights open every page the links lead to.
vi.mock("../context/AuthContext", () => ({
  useAuth: () => ({ capabilities: ["chat", "query_development"] }),
}));

const CSS = readFileSync(resolve(__dirname, "../components/ChatWorkingMark.css"), "utf8");
const ME: ChatAuthor = { kind: "person", name: "Ada Lovelace", picture: null };

function list(messages: ChatMsg[], busy: boolean) {
  return render(
    <ChatMessageList answeredBy={{ kind: "polly" }} messages={messages} busy={busy} me={ME} />,
  );
}

/** The declarations of the first rule whose selector is exactly `selector`, inside `css`. */
function rule(css: string, selector: string): string {
  const esc = selector.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
  const m = new RegExp(`(?:^|[}\\s])${esc}\\s*\\{([^}]*)\\}`).exec(css);
  expect(m, `a rule for ${selector}`).not.toBeNull();
  return m![1];
}

describe("Polly's working mark", () => {
  it("is three dots, announced as working, in place of text while she answers", () => {
    list(
      [
        { role: "user", text: "hi" },
        { role: "assistant", text: "" },
      ],
      true,
    );
    const mark = screen.getByTestId("chat-working-mark");
    expect(mark).toHaveAttribute("role", "status");
    expect(mark).toHaveAccessibleName("Polly is working");
    expect(mark.querySelectorAll(".chat-working-mark-dot")).toHaveLength(3);
    // No static ellipsis text any more.
    expect(screen.getAllByTestId("chat-message")[1]).not.toHaveTextContent("…");
  });

  it("goes away as soon as her answer starts", () => {
    list(
      [
        { role: "user", text: "hi" },
        { role: "assistant", text: "Hel" },
      ],
      true,
    );
    expect(screen.queryByTestId("chat-working-mark")).toBeNull();
    expect(screen.getAllByTestId("chat-message")[1]).toHaveTextContent("Hel");
  });

  it("is not shown when she attached something but wrote nothing", () => {
    const download = {
      kind: "download" as const,
      filename: "rows.csv",
      content_type: "text/csv",
      size: 3,
      data: "YSxi",
    };
    list(
      [
        { role: "user", text: "hi" },
        { role: "assistant", text: "", artifacts: [download] },
      ],
      true,
    );
    expect(screen.queryByTestId("chat-working-mark")).toBeNull();
  });

  it("is not shown once she is done", () => {
    list(
      [
        { role: "user", text: "hi" },
        { role: "assistant", text: "" },
      ],
      false,
    );
    expect(screen.queryByTestId("chat-working-mark")).toBeNull();
    expect(screen.getAllByTestId("chat-message")).toHaveLength(1);
  });

  it("sits in Polly's row", () => {
    list(
      [
        { role: "user", text: "hi" },
        { role: "assistant", text: "" },
      ],
      true,
    );
    const row = screen.getAllByTestId("chat-message")[1];
    expect(within(row).getByTestId("chat-working-mark")).toBeInTheDocument();
    expect(within(row).getByTestId("chat-avatar")).toHaveAttribute("data-author-kind", "polly");
  });
});

describe("Polly's working mark CSS", () => {
  it("pulses the dots in turn with keyframes", () => {
    expect(CSS).toMatch(/@keyframes\s+chat-working-mark-pulse\s*\{/);
    const dot = rule(CSS, ".chat-working-mark-dot");
    expect(dot).toMatch(/animation:\s*chat-working-mark-pulse\s+[\d.]+m?s\s[^;]*infinite/);
    const d2 = rule(CSS, ".chat-working-mark-dot:nth-child(2)");
    const d3 = rule(CSS, ".chat-working-mark-dot:nth-child(3)");
    const delay = (decls: string) => {
      const m = /animation-delay:\s*([\d.]+)(m?s)/.exec(decls);
      expect(m, "an animation-delay").not.toBeNull();
      return Number(m![1]) * (m![2] === "s" ? 1000 : 1);
    };
    expect(delay(d2)).toBeGreaterThan(0);
    expect(delay(d3)).toBeGreaterThan(delay(d2));
  });

  it("paints the dots in a theme colour", () => {
    const dot = rule(CSS, ".chat-working-mark-dot");
    expect(dot).toMatch(/background(-color)?:\s*var\(--mantine-color-[a-z-]+\)/);
  });

  it("stands still under reduced motion, still showing three dots", () => {
    const m = /@media\s*\(prefers-reduced-motion:\s*reduce\)\s*\{([\s\S]*?\})\s*\}/.exec(CSS);
    expect(m, "a reduced-motion block").not.toBeNull();
    const still = rule(m![1], ".chat-working-mark-dot");
    expect(still).toMatch(/animation:\s*none/);
    expect(still).not.toMatch(/display:\s*none|opacity:\s*0\s*;/);
  });
});
