// Copyright (c) 2026 Kenneth Stott
// Canary: 319eb01a-3430-41f6-8772-f1db6d015c80
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// A completion still loading when the editor loses focus never opens afterwards: its popup would
// stand over whatever took the focus (e2e run 52038142177, dialogs-beside-polly at 1900px).

import { afterEach, describe, expect, it } from "vitest";
import {
  autocompletion,
  completionStatus,
  startCompletion,
  type CompletionResult,
} from "@codemirror/autocomplete";
import { EditorState } from "@codemirror/state";
import { EditorView } from "@codemirror/view";
import { closePendingCompletionOnBlur } from "../closePendingCompletionOnBlur";

const wait = (ms: number) => new Promise((r) => setTimeout(r, ms));

let view: EditorView | null = null;
afterEach(() => {
  view?.destroy();
  view = null;
  document.body.innerHTML = "";
});

/** An editor whose one completion source answers only when `answer` is called. */
function editor() {
  let answer: (r: CompletionResult) => void = () => {
    throw new Error("the completion source was never asked");
  };
  const source = () =>
    new Promise<CompletionResult>((resolve) => {
      answer = resolve;
    });
  const parent = document.createElement("div");
  document.body.appendChild(parent);
  view = new EditorView({
    parent,
    state: EditorState.create({
      doc: "SELECT 1 AS id",
      selection: { anchor: 14 },
      extensions: [autocompletion({ override: [source] }), closePendingCompletionOnBlur],
    }),
  });
  return { view, answer: (r: CompletionResult) => answer(r) };
}

const result: CompletionResult = { from: 12, options: [{ label: "id_column" }] };

describe("closePendingCompletionOnBlur", () => {
  it("a completion that answers after the editor lost focus does not open", async () => {
    const { view, answer } = editor();
    view.contentDOM.focus();
    startCompletion(view);
    await wait(80);
    expect(completionStatus(view.state)).toBe("pending");

    view.contentDOM.blur();
    view.contentDOM.dispatchEvent(new FocusEvent("blur"));
    answer(result);
    await wait(80);

    expect(completionStatus(view.state)).toBeNull();
    expect(view.dom.querySelector(".cm-tooltip-autocomplete")).toBeNull();
  });

  it("a completion that answers while the editor keeps focus still opens", async () => {
    const { view, answer } = editor();
    view.contentDOM.focus();
    startCompletion(view);
    await wait(80);
    answer(result);
    await wait(80);

    expect(completionStatus(view.state)).toBe("active");
  });
});
