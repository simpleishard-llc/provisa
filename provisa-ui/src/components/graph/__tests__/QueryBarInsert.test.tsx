// Copyright (c) 2026 Kenneth Stott
// Canary: 9d4f2a61-7c3e-4b85-a0e9-1f6b8d2c5e37
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2433: Insert at cursor from a Polly answer puts the query in the Cypher or SPARQL bar on screen,
// at its cursor (its end before it was opened), and runs nothing.

import { describe, it, expect, vi } from "vitest";
import { act, render, renderHook } from "@testing-library/react";
import { MantineProvider } from "@mantine/core";
import "../../../i18n";
import { QueryBar } from "../QueryBar";
import { useEditorInserter } from "../../../lib/editorInsert";

describe("inserting into the query bar", () => {
  it.each([
    ["cypher", "/graph"],
    ["sparql", "/sparql"],
  ] as const)("the %s bar takes an insert on %s and does not run it", (language, route) => {
    const changed = vi.fn();
    const run = vi.fn();
    const view = render(
      <MantineProvider>
        <QueryBar
          onRun={run}
          initialQuery="MATCH (x:Pet) "
          onQueryChange={changed}
          autoImpute={false}
          namesOf={() => []}
          onToggleAutoImpute={vi.fn()}
          language={language}
        />
      </MantineProvider>,
    );
    const { result } = renderHook(() => useEditorInserter(route));
    expect(result.current).not.toBeNull();
    act(() => result.current!("RETURN x"));
    expect(changed).toHaveBeenLastCalledWith("MATCH (x:Pet) RETURN x");
    expect(run).not.toHaveBeenCalled();
    view.unmount();
    expect(result.current).toBeNull();
  });
});
