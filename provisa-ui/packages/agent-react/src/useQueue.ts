// Copyright (c) 2026 Kenneth Stott
// Canary: ad4d7bfd-1b8e-40b8-a440-35c9d2257296
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// Saying something in a chat that may be answering: what waits, and Stop.

import { useEffect, useRef, useState } from "react";
import type { Conversation } from "./useConversation.js";

/** `onSay`: told of each thing the person says, sent at once or not. */
export function useQueue(
  { busy, send, cancel }: Pick<Conversation, "busy" | "send" | "cancel">,
  onSay?: (text: string) => void,
) {
  // REQ-1815: stopping is told once the turn has ended, so that the prompt box can take focus for
  // the next thing to say.
  const stoppedRef = useRef(false);
  const [stops, setStops] = useState(0);
  const stop = () => {
    stoppedRef.current = true;
    cancel();
  };

  // REQ-1795 (amended 2026-12-17, STOP AND QUEUED PROMPTS): prompts sent while Polly answers, in
  // order. Each can be edited or removed until it is sent; Stop leaves them in place.
  // REQ-2436: a prompt from an inline box keeps that box's ask while it waits.
  const [queue, setQueue] = useState<{ id: number; text: string; ask?: number }[]>([]);
  const queueSeq = useRef(0);
  const [editing, setEditing] = useState<{ id: number; text: string } | null>(null);
  const enqueue = (text: string, ask?: number) =>
    setQueue((q) => [...q, { id: ++queueSeq.current, text, ask }]);
  const unqueue = (id: number) => setQueue((q) => q.filter((item) => item.id !== id));
  const saveEdit = () => {
    if (editing === null) return;
    const text = editing.text.trim();
    // Emptied, the prompt is removed: there is nothing left to send.
    setQueue((q) =>
      text
        ? q.map((item) => (item.id === editing.id ? { ...item, text } : item))
        : q.filter((item) => item.id !== editing.id),
    );
    setEditing(null);
  };
  const sendQueued = (id: number) => {
    const item = queue.find((q) => q.id === id);
    if (item === undefined || busy) return;
    unqueue(id);
    void send(item.text, { ask: item.ask });
  };
  // What the effect below reads when her answer ends: this render's queue and `send`, whose
  // history already holds the answer that just ended.
  const drainRef = useRef({ queue, editing, send });
  useEffect(() => {
    drainRef.current = { queue, editing, send };
  });
  const wasBusyRef = useRef(busy);
  useEffect(() => {
    const ended = wasBusyRef.current && !busy;
    wasBusyRef.current = busy;
    if (!ended) return;
    if (stoppedRef.current) {
      // Stopped: the queue stays as it is (each prompt in it can still be sent, edited or
      // removed), and the prompt box takes focus for the next thing to say.
      stoppedRef.current = false;

      setStops((n) => n + 1);
      return;
    }
    // Her answer ended: the first queued prompt not being edited goes next.
    const { queue: waiting, editing: inEdit, send: sendNow } = drainRef.current;
    const next = waiting.find((item) => item.id !== inEdit?.id);
    if (next === undefined) return;
    setQueue((q) => q.filter((item) => item.id !== next.id));
    void sendNow(next.text, { ask: next.ask });
  }, [busy]);

  /** Say `raw` in the chat, or queue it: REQ-1795 (amended 2026-12-17, STOP AND QUEUED PROMPTS),
   *  while an answer is made a prompt waits and is sent when that answer ends. */
  const say = (raw: string) => {
    const text = raw.trim();
    if (!text) return;
    onSay?.(text);
    if (busy) enqueue(text);
    else void send(text);
  };

  return {
    say,
    /** Queue `text` to be sent when the answer being made ends; `ask`, the inline box it is from
     *  (REQ-2436). */
    enqueue,
    stop,
    /** How many turns the person has stopped, each counted when it ended. */
    stops,
    queue,
    editing,
    setEditing,
    saveEdit,
    sendQueued,
    unqueue,
    /** Drop all that waits. */
    dropQueue: () => {
      setQueue([]);
      setEditing(null);
    },
  };
}
