// Copyright (c) 2026 Kenneth Stott
// Canary: 9c41e7a2-5b08-4d3f-b6e1-2a7f0c8d4e93
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2376: the graph explorers start with an empty editor and a hint, never a generated wildcard
// query; a query the reader saved still comes back.

import { describe, it, expect, vi } from "vitest";
import { render, screen } from "@testing-library/react";
import { MantineProvider } from "@mantine/core";
import "../../../i18n";
import { QueryBar } from "../QueryBar";
import { DEFAULT_QUERY, loadGraphState } from "../graph-persistence";
import { writeBulk } from "../../../lib/bulkStorage";

const HINT = {
  cypher: "Pick a label from the sidebar, or type a Cypher query",
  sparql: "Pick a class from the sidebar, or type a SPARQL query",
} as const;

function bar(language: "cypher" | "sparql", initialQuery?: string) {
  const onRun = vi.fn();
  render(
    <MantineProvider>
      <QueryBar
        onRun={onRun}
        initialQuery={initialQuery}
        onQueryChange={vi.fn()}
        autoImpute={false}
        namesOf={() => []}
        onToggleAutoImpute={vi.fn()}
        language={language}
      />
    </MantineProvider>,
  );
  return onRun;
}

describe("the graph explorer's starting query", () => {
  it.each(["cypher", "sparql"] as const)("is empty for %s", (language) => {
    expect(DEFAULT_QUERY[language]).toBe("");
  });

  it.each(["cypher", "sparql"] as const)(
    "shows the %s hint in an empty bar and runs nothing",
    (language) => {
      const onRun = bar(language);
      expect(screen.getByTestId("graph-query-placeholder")).toHaveTextContent(HINT[language]);
      expect(onRun).not.toHaveBeenCalled();
    },
  );

  it("shows a query given to the bar, not the hint", () => {
    bar("cypher", "MATCH (p:Pet) RETURN p");
    expect(screen.queryByTestId("graph-query-placeholder")).toBeNull();
    const collapsed = document.querySelector(".gf-header-query-collapsed") as HTMLElement;
    expect(collapsed.textContent).toBe("MATCH (p:Pet) RETURN p");
  });

  it.each(["cypher", "sparql"] as const)(
    "starts a %s state with nothing saved as empty",
    async (language) => {
      const state = await loadGraphState(language);
      expect(state.currentQuery).toBe("");
    },
  );

  it("keeps a saved editor query, whatever it is", async () => {
    await writeBulk("provisa.graph.state", {
      frames: [],
      history: [],
      currentQuery: "MATCH (n) RETURN n LIMIT 25",
    });
    expect((await loadGraphState("cypher")).currentQuery).toBe("MATCH (n) RETURN n LIMIT 25");
  });
});
