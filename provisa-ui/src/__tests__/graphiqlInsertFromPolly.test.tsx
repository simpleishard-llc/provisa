// Copyright (c) 2026 Kenneth Stott
// Canary: 7b5e3c28-1d94-4a6f-9c02-e8f4a1b6d953
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2433: Insert at cursor from a Polly answer puts the GraphQL operation in at the operation
// editor's cursor, replacing what is selected there, and runs nothing.

import { describe, it, expect, vi } from "vitest";
import { act, render, renderHook } from "@testing-library/react";
import { useEditorInserter } from "../lib/editorInsert";

const selection = { startLineNumber: 2, startColumn: 3, endLineNumber: 2, endColumn: 3 };
const editor = {
  getSelection: vi.fn(() => selection),
  executeEdits: vi.fn(),
  focus: vi.fn(),
};
let queryEditor: typeof editor | null = null;
vi.mock("@graphiql/react", () => ({
  useGraphiQL: (pick: (s: { queryEditor: typeof editor | null }) => unknown) =>
    pick({ queryEditor }),
}));

import { InsertFromPolly } from "../pages/graphiqlInsertFromPolly";

describe("inserting into the GraphQL operation editor", () => {
  it("publishes no insert until GraphiQL has its editor", () => {
    queryEditor = null;
    render(<InsertFromPolly />);
    const { result } = renderHook(() => useEditorInserter("/query"));
    expect(result.current).toBeNull();
  });

  it("puts the operation in at the cursor, and is gone with the page", () => {
    queryEditor = editor;
    const page = render(<InsertFromPolly />);
    const { result } = renderHook(() => useEditorInserter("/query"));
    act(() => result.current!("orders { id }"));
    expect(editor.executeEdits).toHaveBeenCalledWith("polly", [
      { range: selection, text: "orders { id }", forceMoveMarkers: true },
    ]);
    expect(editor.focus).toHaveBeenCalled();
    page.unmount();
    expect(result.current).toBeNull();
  });
});
