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
import { act, fireEvent, render, renderHook, waitFor } from "@testing-library/react";
import { EditorView } from "@codemirror/view";
import { MantineProvider } from "@mantine/core";
import "../../../i18n";
import { QueryBar } from "../QueryBar";
import { useEditorInserter } from "../../../lib/editorInsert";

// CodeMirror measures text with Range.getClientRects, which jsdom does not implement.
Range.prototype.getClientRects = () => [] as unknown as DOMRectList;
Range.prototype.getBoundingClientRect = () => new DOMRect();

const SPARQL = "SELECT ?o WHERE { ?o a :Order }";

function sparqlBar(changed: (q: string) => void) {
  return render(
    <MantineProvider>
      <QueryBar
        onRun={vi.fn()}
        initialQuery={SPARQL}
        onQueryChange={changed}
        autoImpute={false}
        namesOf={() => []}
        onToggleAutoImpute={vi.fn()}
        language="sparql"
      />
    </MantineProvider>,
  );
}

async function openBar(): Promise<EditorView> {
  fireEvent.click(document.querySelector(".gf-header-query-collapsed")!);
  const content = await waitFor(() => {
    const el = document.querySelector(".cm-content");
    expect(el).not.toBeNull();
    return el as HTMLElement;
  });
  return EditorView.findFromDOM(content)!;
}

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

  it("opened, the bar takes the insert at its cursor", async () => {
    const changed = vi.fn();
    sparqlBar(changed);
    const view = await openBar();
    act(() => view.dispatch({ selection: { anchor: 7 } }));
    const { result } = renderHook(() => useEditorInserter("/sparql"));
    act(() => result.current!("DISTINCT "));
    expect(view.state.doc.toString()).toBe("SELECT DISTINCT ?o WHERE { ?o a :Order }");
  });

  it("closed after the reader left its cursor mid-text, the insert goes there and the bar opens with the cursor after it", async () => {
    const changed = vi.fn();
    sparqlBar(changed);
    const opened = await openBar();
    act(() => opened.dispatch({ selection: { anchor: 7 } }));
    act(() => {
      opened.contentDOM.focus();
    });
    act(() => {
      opened.contentDOM.blur();
    });
    await waitFor(() => expect(document.querySelector(".cm-content")).toBeNull());
    const { result } = renderHook(() => useEditorInserter("/sparql"));
    act(() => result.current!("DISTINCT "));
    expect(changed).toHaveBeenLastCalledWith("SELECT DISTINCT ?o WHERE { ?o a :Order }");
    const reopened = EditorView.findFromDOM(
      await waitFor(() => {
        const el = document.querySelector(".cm-content");
        expect(el).not.toBeNull();
        return el as HTMLElement;
      }),
    )!;
    expect(reopened.state.selection.main.head).toBe(16);
  });

  it("first opened, the cursor is at the end", async () => {
    sparqlBar(vi.fn());
    const view = await openBar();
    expect(view.state.selection.main.head).toBe(SPARQL.length);
  });
});
