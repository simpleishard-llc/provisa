// Copyright (c) 2026 Kenneth Stott
// Canary: 27586fb8-732e-469a-9bf5-9c62799a1585
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// What a chat asks of its person and waits for: a change to confirm, a choice (REQ-1810), one of
// each at a time. What was asked and answered joins the conversation, so that it stays a complete
// record of the exchange.

import { useRef, useState } from "react";
import type { ChoiceAnswer, ConfirmRequest, PresentChoiceRequest } from "./clientTools.js";

/** The words the person's answers are recorded in. */
export interface AnswerWords {
  confirmed: string;
  cancelled: string;
  choiceClosed: string;
  choiceNone: string;
  yes: string;
  no: string;
}

/** How a tool of the browser's asks the person, and waits for their answer. */
export interface PersonAsks {
  confirm: (opts: ConfirmRequest) => Promise<boolean>;
  presentChoice: (req: PresentChoiceRequest) => Promise<ChoiceAnswer>;
}

export function usePersonRequests(
  push: (message: { role: "user" | "assistant"; text: string }) => void,
  words: AnswerWords,
) {
  // A single pending confirmation at a time — confirm-gated tools await this Promise before the
  // client tool executor returns its result.
  const pendingResolveRef = useRef<((ok: boolean) => void) | null>(null);
  const [confirmState, setConfirmState] = useState<ConfirmRequest | null>(null);
  const confirm = (opts: ConfirmRequest): Promise<boolean> =>
    new Promise((resolve) => {
      pendingResolveRef.current = resolve;
      // REQ-2114: a change made through the admin API is shown in the conversation, and the
      // person's answer is recorded there, so the transcript says what was done and who agreed.
      if (opts.detail !== undefined) {
        push({
          role: "assistant",
          text: `${opts.refused === undefined ? "" : `${opts.refused}\n\n`}${opts.message}\n\n\`\`\`\n${opts.detail}\n\`\`\``,
        });
      }
      setConfirmState(opts);
    });
  const resolveConfirm = (ok: boolean) => {
    if (confirmState?.detail !== undefined) {
      push({ role: "user", text: ok ? words.confirmed : words.cancelled });
    }
    setConfirmState(null);
    pendingResolveRef.current?.(ok);
    pendingResolveRef.current = null;
  };

  // REQ-1810: present_choice's widget — a single pending question at a time, same await-a-Promise
  // shape as `confirm` above, generalized to carry the answer's actual value (not just ok/cancel).
  // Each question has an id of its own, so that its widget starts afresh.
  const pendingChoiceResolveRef = useRef<((answer: ChoiceAnswer) => void) | null>(null);
  const [choiceState, setChoiceState] = useState<(PresentChoiceRequest & { id: number }) | null>(
    null,
  );
  const choiceSeq = useRef(0);
  const presentChoice = (req: PresentChoiceRequest): Promise<ChoiceAnswer> =>
    new Promise((resolve) => {
      pendingChoiceResolveRef.current = resolve;
      choiceSeq.current += 1;
      setChoiceState({ ...req, id: choiceSeq.current });
      // REQ-1818: the question itself is tool INPUT, never part of the model's own streamed text
      // — without this the transcript shows the answer with no question it was answering. Recorded
      // as the assistant's own message so the chat window stays a complete record of the exchange.
      push({ role: "assistant", text: req.question });
    });
  // REQ-1813: record what was picked as an ordinary chat message, so the choice has a visible,
  // scrollable trace in the conversation instead of vanishing once the widget closes.
  const describeChoice = (answer: ChoiceAnswer): string => {
    if (answer === null) return words.choiceClosed;
    if (typeof answer === "boolean") return answer ? words.yes : words.no;
    if (Array.isArray(answer)) return answer.length > 0 ? answer.join(", ") : words.choiceNone;
    return answer;
  };
  const resolveChoice = (answer: ChoiceAnswer) => {
    setChoiceState(null);
    push({ role: "user", text: describeChoice(answer) });
    pendingChoiceResolveRef.current?.(answer);
    pendingChoiceResolveRef.current = null;
  };

  /** Take back what was asked, unanswered: the conversation it was asked in is over. */
  const withdraw = () => {
    setConfirmState(null);
    pendingResolveRef.current?.(false);
    pendingResolveRef.current = null;
    setChoiceState(null);
    pendingChoiceResolveRef.current?.(null);
    pendingChoiceResolveRef.current = null;
  };

  return {
    confirm,
    confirmState,
    resolveConfirm,
    presentChoice,
    choiceState,
    resolveChoice,
    withdraw,
  };
}
