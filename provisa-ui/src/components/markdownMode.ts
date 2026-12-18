// Copyright (c) 2026 Kenneth Stott
// Canary: 9d41c6a2-3b7e-4f05-a8d1-6e2c0b9f4a73
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2185 (amended 2026-12-18): Markdown mode for the app's code editor, a stream parser on the
// CodeMirror the editor already uses (no further package): # headings, fenced and inline code,
// block quotes, list marks, emphasis and links are highlighted; everything else is text.

// Requirements: REQ-2185

import type { StreamParser } from "@codemirror/language";

interface MarkdownState {
  /** Inside a ``` fence. */
  fenced: boolean;
}

export const markdownMode: StreamParser<MarkdownState> = {
  name: "markdown",
  startState: () => ({ fenced: false }),
  copyState: (s) => ({ ...s }),
  token(stream, state) {
    if (stream.sol() && stream.match(/^\s*(```|~~~)/)) {
      state.fenced = !state.fenced;
      stream.skipToEnd();
      return "meta";
    }
    if (state.fenced) {
      stream.skipToEnd();
      return "monospace";
    }
    if (stream.sol()) {
      if (stream.match(/^#{1,6}\s.*$/)) return "heading";
      if (stream.match(/^\s*>/)) return "quote";
      if (stream.match(/^\s*([-*+]|\d+[.)])\s/)) return "list";
      if (stream.match(/^\s*([-*_]\s*){3,}$/)) return "contentSeparator";
    }
    if (stream.match(/^`[^`]*`/)) return "monospace";
    if (stream.match(/^(\*\*|__)(?=\S)[^*_]*?\S\1/)) return "strong";
    if (stream.match(/^(\*|_)(?=\S)[^*_]*?\S\1/)) return "emphasis";
    if (stream.match(/^!?\[[^\]]*\]\([^)]*\)/)) return "link";
    stream.next();
    stream.eatWhile(/[^`*_![\n]/);
    return null;
  },
};
