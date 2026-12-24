// Copyright (c) 2026 Kenneth Stott
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2469: chat is a right of its own. The chat is shown to who holds it; chat opens no page that
// writes queries and query_development opens no chat; an answer offers no link to a page the
// person cannot open.

import { readFileSync } from "node:fs";
import { join } from "node:path";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { screen } from "@testing-library/react";

const auth = vi.hoisted(() => ({ capabilities: [] as string[], demonstrated: [] as string[] }));
vi.mock("../context/AuthContext", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../context/AuthContext")>()),
  useAuth: () => ({ ...auth, loading: false, availableRoles: [], roles: [] }),
}));

import { ChatArtifact } from "../components/ChatArtifact";
import { MarkdownLink } from "../components/DocsLink";
import { NAV_GROUPS, landingPath } from "../components/navGroups";
import { QueryIt } from "../components/QueryIt";
import { RELATIONSHIP_SURFACES } from "../components/relationships/relationshipQueries";
import { meetsRequirement } from "../lib/capabilities";
import { renderWithProviders } from "../test-utils/render";
import { TOUR_STEPS, tourItinerary } from "../tour/tourSteps";

const ASKER = ["chat", "usage", "glossary_read", "data_product_read"];
const BUILDER = ["query_development", "usage", "glossary_read", "data_product_read"];

beforeEach(() => {
  auth.capabilities = ASKER;
  auth.demonstrated = [];
});

const explorePages = (held: string[]) =>
  NAV_GROUPS.find((g) => g.id === "explore")!
    .items.filter((i) => meetsRequirement(held, i))
    .map((i) => i.to);

describe("the chat and the Explore pages", () => {
  it("chat opens the chat page and no other page of Explore", () => {
    expect(explorePages(ASKER)).toEqual(["/explore"]);
  });

  it("query_development opens every page of Explore but the chat", () => {
    const all = NAV_GROUPS.find((g) => g.id === "explore")!.items.map((i) => i.to);
    expect(explorePages(BUILDER)).toEqual(all.filter((to) => to !== "/explore"));
  });

  it("does not change the page the app opens on", () => {
    const before = ASKER.filter((c) => c !== "chat");
    expect(landingPath(ASKER, false)).toBe(landingPath(before, false));
  });

  it("draws Polly's panel for a holder of chat", () => {
    const app = readFileSync(join(__dirname, "../App.tsx"), "utf8");
    expect(app).toMatch(/<CapabilityGate capability="chat">\s*<ChatPanel \/>\s*<\/CapabilityGate>/);
    expect(app.match(/<ChatPanel \/>/g)).toHaveLength(1);
  });

  it("the tour refers to Polly for a holder of chat", () => {
    const polly = TOUR_STEPS.flatMap((s, i) => (s.pollyOpen ? [i] : []));
    const kept = (chat: boolean) =>
      tourItinerary((c) => c !== "chat" || chat).filter((i) => polly.includes(i));
    expect(kept(true)).toEqual(polly);
    expect(kept(false)).toEqual([]);
  });
});

describe("an answer's links", () => {
  const answer = (href: string) =>
    renderWithProviders(<MarkdownLink href={href}>the page</MarkdownLink>);

  it.each(["/sql", "/graph?q=1", `${window.location.origin}/query#top`])(
    "leaves %s as words for who may not open it",
    (href) => {
      answer(href);
      expect(screen.getByText("the page")).toBeInTheDocument();
      expect(screen.queryByRole("link")).toBeNull();
    },
  );

  it("links the same page for who may open it", () => {
    auth.capabilities = BUILDER;
    answer("/sql");
    expect(screen.getByRole("link")).toHaveAttribute("href", "/sql");
  });

  it.each(["/data-products", "https://example.com/sql", "mailto:ada@example.com"])(
    "keeps the link to %s",
    (href) => {
      answer(href);
      expect(screen.getByRole("link")).toHaveAttribute("href", href);
    },
  );

  it.each([
    [ASKER, 0],
    [BUILDER, 1],
  ])("offers the Graph page on a drawing to who may open it: %j", (held, shown) => {
    auth.capabilities = held;
    renderWithProviders(
      <ChatArtifact
        artifact={
          { kind: "graph", png: "", cypher: "MATCH (n) RETURN n", nodes: 1, edges: 0 } as never
        }
      />,
    );
    expect(screen.getByTestId("chat-graph-download")).toBeInTheDocument();
    expect(screen.queryAllByTestId("chat-graph-open")).toHaveLength(shown);
  });
});

describe("an object's Query it links", () => {
  const surfaces = (held: string[]) => {
    auth.capabilities = held;
    renderWithProviders(
      <QueryIt
        surfaces={RELATIONSHIP_SURFACES}
        onChoose={() => {}}
        labelOf={(s) => s}
        testIdPrefix="t"
      />,
    );
    return RELATIONSHIP_SURFACES.filter((s) => screen.queryByTestId(`t-query-${s}`) !== null);
  };

  it("offers the chat alone to a holder of chat", () => {
    expect(surfaces(ASKER)).toEqual(["mcp"]);
  });

  it("offers every surface but the chat to a holder of query_development", () => {
    expect(surfaces(BUILDER)).toEqual(RELATIONSHIP_SURFACES.filter((s) => s !== "mcp"));
  });
});
