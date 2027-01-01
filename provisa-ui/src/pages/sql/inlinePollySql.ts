// Copyright (c) 2026 Kenneth Stott
// Canary: 9c3e7a15-2b84-4d6f-a019-5e8d2c7b4f61
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2436: the inline Polly asks a query editor offers, from a selection or from an error under it.
// What is asked about is the editor's selection, or its whole text when nothing is selected; an
// answer's statement goes back there only when the reader chooses Replace selection or Insert
// below, and only while the editor still holds what was asked about.

import type { EditorView } from "@codemirror/view";
import type { TFunction } from "i18next";
import type { InlineAnchor, InlineApply, InlineAskRequest } from "../../context/pollyState";
import { elementAnchor } from "../../components/inlinePollyReady";

/** The language an editor holds: its name in a sentence and its code fence's tag. */
export interface EditorLanguage {
  name: string;
  fence: string;
}

export const SQL_LANGUAGE: EditorLanguage = { name: "SQL", fence: "sql" };

/** What an ask is about: the selection, or the whole text when nothing is selected. */
function target(view: EditorView) {
  const sel = view.state.selection.main;
  const doc = view.state.doc;
  const [from, to] = sel.empty ? [0, doc.length] : [sel.from, sel.to];
  return { from, to, text: doc.sliceString(from, to) };
}

/** The whole text: an error is the statement's as it was run, whatever is selected now. */
function whole(view: EditorView) {
  const doc = view.state.doc;
  return { from: 0, to: doc.length, text: doc.toString() };
}

/** Under the end of what was asked about, while it is in view; at the edge of the editor's view it
 *  is scrolled past while it is not. CodeMirror draws text well past its view, so it gives a place
 *  for a spot nobody sees; for one it has not drawn, none, and the box goes under the editor. */
function selectionAnchor(view: EditorView, pos: number): InlineAnchor {
  return {
    rect: () => {
      if (!view.dom.isConnected) return null;
      const seen = view.scrollDOM.getBoundingClientRect();
      const at = view.coordsAtPos(pos);
      if (at === null) return seen;
      const inView = (y: number) => Math.min(Math.max(y, seen.top), seen.bottom);
      return { left: at.left, top: inView(at.top), bottom: inView(at.bottom) };
    },
  };
}

/** Writes into `view` at `from`..`to` only while it still holds `original` there. */
export function editorApply(
  view: EditorView,
  from: number,
  to: number,
  original: string,
  changed: string,
): InlineApply {
  const holds = () => view.state.doc.sliceString(from, to) === original;
  return {
    replace: (text) => {
      if (!holds()) return changed;
      view.dispatch({
        changes: { from, to, insert: text },
        selection: { anchor: from + text.length },
      });
      return null;
    },
    insertBelow: (text) => {
      if (!holds()) return changed;
      const at = view.state.doc.lineAt(to).to;
      const insert = `\n${text}`;
      view.dispatch({ changes: { from: at, insert }, selection: { anchor: at + insert.length } });
      return null;
    },
  };
}

/** An ask from the editor: Explain, Fix, Optimize, or a typed request about the selection. */
export function editorAsk(view: EditorView, lang: EditorLanguage, t: TFunction): InlineAskRequest {
  const { from, to, text } = target(view);
  const vars = { lang: lang.name, fence: lang.fence, text };
  return {
    anchor: selectionAnchor(view, to),
    returnFocus: () => view.focus(),
    actions: [
      {
        label: t("inlinePolly.explain"),
        testId: "inline-polly-explain",
        prompt: t("inlinePolly.promptExplain", vars),
      },
      {
        label: t("inlinePolly.fix"),
        testId: "inline-polly-fix",
        prompt: t("inlinePolly.promptFix", vars),
      },
      {
        label: t("inlinePolly.optimize"),
        testId: "inline-polly-optimize",
        prompt: t("inlinePolly.promptOptimize", vars),
      },
    ],
    typed: (request) => t("inlinePolly.promptTyped", { ...vars, request }),
    apply: editorApply(view, from, to, text, t("inlinePolly.editorChanged")),
    holdScreen: true,
  };
}

/** An ask from an error the editor's text raised: Explain, Fix, or a typed request. It is about
 *  the whole text, every statement of a batch, whatever is selected: that is what was run, and a
 *  fix replaces the whole text. */
export function errorAsk(
  view: EditorView,
  trigger: HTMLElement,
  error: string,
  lang: EditorLanguage,
  t: TFunction,
): InlineAskRequest {
  const { from, to, text } = whole(view);
  const vars = { lang: lang.name, fence: lang.fence, text, error };
  return {
    anchor: elementAnchor(trigger),
    returnFocus: () => trigger.focus(),
    actions: [
      {
        label: t("inlinePolly.explain"),
        testId: "inline-polly-explain",
        prompt: t("inlinePolly.promptErrorExplain", vars),
      },
      {
        label: t("inlinePolly.fix"),
        testId: "inline-polly-fix",
        prompt: t("inlinePolly.promptErrorFix", vars),
      },
    ],
    typed: (request) => t("inlinePolly.promptErrorTyped", { ...vars, request }),
    apply: editorApply(view, from, to, text, t("inlinePolly.editorChanged")),
    holdScreen: true,
  };
}

/** An ask from a result column's header: Describe this column, or Filter (finished by the reader).
 *  Only the column's name and type and the statement are sent, never a row's values. Filtering is
 *  what the reader asked for, so she may set the grid's filter herself (REQ-2430). */
export function columnAsk(
  trigger: HTMLElement,
  column: string,
  type: string,
  statement: string,
  t: TFunction,
): InlineAskRequest {
  const vars = { column, type, statement };
  return {
    anchor: elementAnchor(trigger),
    returnFocus: () => trigger.focus(),
    actions: [
      {
        label: t("inlinePolly.filter"),
        testId: "inline-polly-filter",
        prefill: t("inlinePolly.prefillFilter", vars),
      },
      {
        label: t("inlinePolly.describeColumn"),
        testId: "inline-polly-describe",
        prompt: t("inlinePolly.promptDescribeColumn", vars),
      },
    ],
    typed: (request) => t("inlinePolly.promptColumnTyped", { ...vars, request }),
    holdScreen: false,
  };
}
