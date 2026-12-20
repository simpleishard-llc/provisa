// Copyright (c) 2026 Kenneth Stott
// Canary: aab156f9-0262-41ec-96cf-33bb9aa84ee6
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-1795 (amended 2026-12-17): Polly's prompt box keeps a shell-style history of the prompts the
// user sent, saved in the browser per viewer (newest last, at most PROMPT_HISTORY_LIMIT) so it
// survives reloads and new sessions. Up arrow with the caret on the first line steps back; Down
// arrow with the caret on the last line steps forward and, past the newest, returns the draft that
// was being typed. Anywhere else the arrows move the caret as usual.

import { useRef, type KeyboardEvent } from "react";
import { getStoredJson, setStored, viewer } from "../lib/browserStorage";

export const PROMPT_HISTORY_LIMIT = 200;

/** The browser storage key the viewer's prompt history is saved under (scoped per control plane and org). */
export function promptHistoryKey(): string {
  return `polly.prompt_history.${viewer()}`;
}

function readHistory(): string[] {
  // Nothing saved yet is an empty history.
  return getStoredJson<string[]>(promptHistoryKey()) ?? [];
}

export function usePromptHistory(draft: string, setDraft: (value: string) => void) {
  // The entry shown, counted from the oldest; null while the draft is shown.
  const indexRef = useRef<number | null>(null);
  // The draft being typed when the user first stepped back.
  const draftRef = useRef("");

  const record = (prompt: string) => {
    indexRef.current = null;
    const text = prompt.trim();
    if (!text) return;
    const history = readHistory();
    if (history[history.length - 1] === text) return;
    const next = [...history, text].slice(-PROMPT_HISTORY_LIMIT);
    setStored(promptHistoryKey(), JSON.stringify(next));
  };

  const onKeyDown = (e: KeyboardEvent<HTMLTextAreaElement>) => {
    if (e.key !== "ArrowUp" && e.key !== "ArrowDown") return;
    if (e.shiftKey || e.altKey || e.ctrlKey || e.metaKey) return;
    const box = e.currentTarget;
    const value = box.value;
    if (e.key === "ArrowUp") {
      if (value.slice(0, box.selectionStart).includes("\n")) return;
      const history = readHistory();
      if (history.length === 0) return;
      const at = indexRef.current;
      if (at === 0) {
        e.preventDefault();
        return;
      }
      if (at === null) draftRef.current = draft;
      const next = at === null ? history.length - 1 : Math.min(at, history.length) - 1;
      e.preventDefault();
      indexRef.current = next;
      setDraft(history[next]);
      return;
    }
    if (indexRef.current === null) return;
    if (value.slice(box.selectionEnd).includes("\n")) return;
    e.preventDefault();
    const history = readHistory();
    const next = indexRef.current + 1;
    if (next >= history.length) {
      indexRef.current = null;
      setDraft(draftRef.current);
      return;
    }
    indexRef.current = next;
    setDraft(history[next]);
  };

  return { onKeyDown, record };
}
