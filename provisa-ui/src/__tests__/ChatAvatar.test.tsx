// Copyright (c) 2026 Kenneth Stott
// Canary: db2cb437-0b8c-4956-9a1d-f3357c31b2cf
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-1795 (amended 2026-12-17, AVATARS AND EMOJI): every message carries its author's avatar.
// Polly's is the parrot emoji (amended 2026-12-20, POLLY AVATAR IS THE EMOJI, LARGER), a bot's a
// default bot avatar, a person's their sign-in picture when they have one and otherwise a default
// person avatar showing their initials. Every avatar is larger than before (24px) and sits on a
// filled background that contrasts at least 3:1 with the conversation panel in light and dark.

import { describe, it, expect } from "vitest";
import { render, screen } from "../test-utils/render";
import { ChatAvatar } from "../components/ChatAvatar";
import { personName, type ChatAuthor } from "../components/chatAuthor";
import { readFileSync } from "node:fs";
import { resolve } from "node:path";
import { theme } from "../theme/theme";
import { BRAND, SCALES } from "../theme/palette";

// The conversation panel draws no background of its own: it shows the page body, painted with the
// --bg token tokens.css sets per scheme (measured in the rendered panel: #ffffff light, #0f1117 dark).
const TOKENS = readFileSync(resolve(__dirname, "../theme/tokens.css"), "utf8");
function panelBg(scheme: "light" | "dark"): string {
  const block = new RegExp(
    `:root\\[data-mantine-color-scheme="${scheme}"\\]\\s*\\{[^}]*?--bg:\\s*(#[0-9a-fA-F]{6})`,
  ).exec(TOKENS);
  expect(block, `tokens.css sets --bg for ${scheme}`).not.toBeNull();
  return block![1];
}
const PANEL_BG = { light: panelBg("light"), dark: panelBg("dark") };
const MD_AVATAR = "calc(2.375rem * var(--mantine-scale))"; // Mantine's md avatar, 38px

function luminance(hex: string): number {
  const [r, g, b] = [1, 3, 5].map((i) => {
    const c = parseInt(hex.slice(i, i + 2), 16) / 255;
    return c <= 0.04045 ? c / 12.92 : ((c + 0.055) / 1.055) ** 2.4;
  });
  return 0.2126 * r + 0.7152 * g + 0.0722 * b;
}

function contrast(a: string, b: string): number {
  const [x, y] = [luminance(a), luminance(b)].sort((p, q) => q - p);
  return (x + 0.05) / (y + 0.05);
}

/** The hex a `var(--mantine-color-<name>-<shade>)` background resolves to in the app's theme. */
function tokenHex(cssVar: string): string {
  const m = /^var\(--mantine-color-([a-z]+)-(\d)\)$/.exec(cssVar);
  expect(m, `a fixed theme token, got ${cssVar}`).not.toBeNull();
  const [, name, shade] = m!;
  const scale = name === "brand" ? BRAND : (SCALES as Record<string, readonly string[]>)[name];
  expect(theme.colors?.[name], `${name} is a theme colour`).toBeDefined();
  return scale[Number(shade)];
}

const AUTHORS: ChatAuthor[] = [
  { kind: "polly" },
  { kind: "bot", name: "Release bot" },
  { kind: "person", name: "Ada Lovelace", picture: null },
  { kind: "person", name: null, picture: null },
];

describe("ChatAvatar", () => {
  it("shows Polly as the parrot emoji, not a drawn parrot head", () => {
    render(<ChatAvatar author={{ kind: "polly" }} />);
    const avatar = screen.getByTestId("chat-avatar");
    expect(avatar).toHaveAttribute("data-author-kind", "polly");
    expect(avatar).toHaveTextContent("🦜");
    expect(avatar.querySelector('svg[data-icon="parrot-head"]')).toBeNull();
    expect(avatar).toHaveAccessibleName("Polly");
  });

  it.each(AUTHORS)("draws the $kind avatar at Mantine's md size, larger than before", (author) => {
    render(<ChatAvatar author={author} />);
    const avatar = screen.getByTestId("chat-avatar");
    expect(avatar.style.getPropertyValue("--avatar-size")).toBe(MD_AVATAR);
  });

  it.each(AUTHORS)(
    "puts the $kind avatar on a filled theme colour contrasting 3:1 with the panel in both themes",
    (author) => {
      render(<ChatAvatar author={author} />);
      const avatar = screen.getByTestId("chat-avatar");
      const bg = tokenHex(avatar.style.getPropertyValue("--avatar-bg"));
      expect(contrast(bg, PANEL_BG.light)).toBeGreaterThanOrEqual(3);
      expect(contrast(bg, PANEL_BG.dark)).toBeGreaterThanOrEqual(3);
    },
  );

  it("shows a bot as the default bot avatar", () => {
    render(<ChatAvatar author={{ kind: "bot", name: "Release bot" }} />);
    const avatar = screen.getByTestId("chat-avatar");
    expect(avatar).toHaveAttribute("data-author-kind", "bot");
    expect(screen.getByTestId("chat-avatar-bot")).toBeInTheDocument();
    expect(avatar).toHaveAccessibleName("Release bot");
  });

  it("shows a person's sign-in picture when they have one", () => {
    render(
      <ChatAvatar
        author={{ kind: "person", name: "Ada Lovelace", picture: "https://example.test/ada.png" }}
      />,
    );
    const avatar = screen.getByTestId("chat-avatar");
    expect(avatar).toHaveAttribute("data-author-kind", "person");
    const img = avatar.querySelector("img");
    expect(img).not.toBeNull();
    expect(img).toHaveAttribute("src", "https://example.test/ada.png");
    expect(img).toHaveAttribute("alt", "Ada Lovelace");
  });

  it("shows a person's initials when they have no picture", () => {
    render(<ChatAvatar author={{ kind: "person", name: "Ada Lovelace", picture: null }} />);
    const avatar = screen.getByTestId("chat-avatar");
    expect(avatar.querySelector("img")).toBeNull();
    expect(avatar).toHaveTextContent("AL");
  });

  it("shows the default person avatar when neither a picture nor a name is known", () => {
    render(<ChatAvatar author={{ kind: "person", name: null, picture: null }} />);
    const avatar = screen.getByTestId("chat-avatar");
    expect(avatar.querySelector("img")).toBeNull();
    expect(avatar.textContent).toBe("");
    expect(avatar.querySelector("svg")).not.toBeNull();
  });
});

describe("personName", () => {
  it("is the given and family names when the person entered them", () => {
    expect(
      personName({
        givenName: "Ada",
        familyName: "Lovelace",
        displayName: "ada99",
        email: "ada@x.io",
      }),
    ).toBe("Ada Lovelace");
  });

  it("is the sign-in display name when no names were entered", () => {
    expect(
      personName({ givenName: null, familyName: null, displayName: "Ada L", email: "ada@x.io" }),
    ).toBe("Ada L");
  });

  it("is the email's name part when nothing else is known", () => {
    expect(
      personName({ givenName: null, familyName: null, displayName: null, email: "ada@x.io" }),
    ).toBe("ada");
  });

  it("is null when nothing is known", () => {
    expect(
      personName({ givenName: null, familyName: null, displayName: null, email: null }),
    ).toBeNull();
  });
});
