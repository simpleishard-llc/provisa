// Copyright (c) 2026 Kenneth Stott
// Canary: 58ef7c62-cb38-4d50-89aa-855cb8b58943
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2277 rule 17: the Cypher and SPARQL run button names its shortcut in the viewer's OS key
// names, never the Mac's on every OS; so does the empty graph's hint.

import { describe, it, expect, vi } from "vitest";
import { render, screen } from "@testing-library/react";
import { MantineProvider } from "@mantine/core";
import "../../../i18n";
import { QueryBar } from "../QueryBar";
import { GraphStreamEmpty } from "../GraphStreamEmpty";

describe("the query bar's run shortcut", () => {
  it("is named in this OS's keys", () => {
    render(
      <MantineProvider>
        <QueryBar
          onRun={vi.fn()}
          initialQuery="MATCH (x:Pet) RETURN x"
          onQueryChange={vi.fn()}
          autoImpute={false}
          namesOf={() => []}
          onToggleAutoImpute={vi.fn()}
          language="cypher"
        />
      </MantineProvider>,
    );
    const run = document.querySelector(".graph-run-btn") as HTMLElement;
    // jsdom's user agent is not a Mac's.
    expect(run).toHaveAttribute("aria-label", "Run query (Ctrl+Enter)");
    expect(run).toHaveAttribute("aria-keyshortcuts", "Control+Enter");
  });

  it("is named in this OS's keys on the empty graph", () => {
    render(
      <MantineProvider>
        <GraphStreamEmpty sparql={false} />
      </MantineProvider>,
    );
    const empty = screen.getByTestId("graph-empty-state");
    expect(empty.textContent).toContain("Ctrl+Enter to run");
    expect(empty.textContent).not.toContain("⌘");
  });
});
