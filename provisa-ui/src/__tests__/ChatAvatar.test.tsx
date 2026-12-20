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
// Polly's is a parrot head drawn as an icon (amended 2026-12-19, POLLY ROWS AND HEAD), a bot's a default bot avatar, a person's their sign-in picture when
// they have one and otherwise a default person avatar showing their initials.

import { describe, it, expect } from "vitest";
import { render, screen } from "../test-utils/render";
import { ChatAvatar } from "../components/ChatAvatar";
import { personName } from "../components/chatAuthor";

describe("ChatAvatar", () => {
  it("shows Polly as the parrot-head icon, not the full-body parrot emoji", () => {
    render(<ChatAvatar author={{ kind: "polly" }} />);
    const avatar = screen.getByTestId("chat-avatar");
    expect(avatar).toHaveAttribute("data-author-kind", "polly");
    expect(avatar).not.toHaveTextContent("🦜");
    const icon = avatar.querySelector('svg[data-icon="parrot-head"]');
    expect(icon).not.toBeNull();
    // The app's icon style: a 24 grid stroked in the text colour, so it follows the theme.
    expect(icon).toHaveAttribute("viewBox", "0 0 24 24");
    expect(icon).toHaveAttribute("stroke", "currentColor");
    expect(avatar).toHaveAccessibleName("Polly");
  });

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
