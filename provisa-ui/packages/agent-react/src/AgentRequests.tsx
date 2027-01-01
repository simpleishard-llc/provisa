// Copyright (c) 2026 Kenneth Stott
// Canary: 0cc4b429-e9c6-4a90-882f-679c3c37a5d9
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// What the chat asks of its person, in the conversation's own place: a change to confirm, read whole
// before it is sent, and a choice.

import { useState } from "react";
import type { ChoiceAnswer, PresentChoiceRequest } from "./clientTools.js";
import type { AgentChatLabels } from "./labels.js";
import type { AgentChatSession } from "./useAgentChat.js";

export function AgentRequests({
  chat,
  labels,
}: {
  chat: AgentChatSession;
  labels: AgentChatLabels;
}) {
  const { confirmation, choice } = chat;
  return (
    <>
      {confirmation !== null && (
        <div className="provisa-chat-request" role="alertdialog" aria-label={confirmation.title}>
          <p className="provisa-chat-request-title">{confirmation.title}</p>
          <p>{confirmation.message}</p>
          {confirmation.detail !== undefined && <pre>{confirmation.detail}</pre>}
          <div className="provisa-chat-actions">
            <button
              type="button"
              className="provisa-chat-primary"
              onClick={() => chat.confirm(true)}
            >
              {labels.confirm}
            </button>
            <button type="button" onClick={() => chat.confirm(false)}>
              {labels.cancel}
            </button>
          </div>
        </div>
      )}
      {choice !== null && (
        <Choice key={choice.id} asked={choice} onAnswer={chat.choose} labels={labels} />
      )}
    </>
  );
}

function Choice({
  asked,
  onAnswer,
  labels,
}: {
  asked: PresentChoiceRequest;
  onAnswer: (answer: ChoiceAnswer) => void;
  labels: AgentChatLabels;
}) {
  const { mode, options = [] } = asked;
  // REQ-1816: the options recommended arrive selected.
  const [picked, setPicked] = useState<string[]>(asked.recommended ?? []);
  // The options are never all there is: every question also takes the person's own words.
  const [other, setOther] = useState<string | null>(null);
  const said = other?.trim() ?? "";
  const pick = (option: string, on: boolean) => {
    if (mode === "single") {
      setOther(null);
      setPicked([option]);
    } else setPicked((held) => (on ? [...held, option] : held.filter((p) => p !== option)));
  };
  const pickOther = (on: boolean) => {
    setOther(on ? "" : null);
    if (mode === "single") setPicked([]);
  };
  const submit = () => {
    if (mode === "multi") onAnswer(said ? [...picked, said] : picked);
    else onAnswer(other === null ? picked[0] : said);
  };
  const type = mode === "multi" ? "checkbox" : "radio";
  return (
    <fieldset className="provisa-chat-request">
      <legend className="provisa-chat-request-title">{asked.question}</legend>
      {options.map((option) => (
        <label key={option}>
          <input
            type={type}
            checked={picked.includes(option)}
            onChange={(e) => pick(option, e.currentTarget.checked)}
          />
          {option}
        </label>
      ))}
      {mode !== "yes_no" && (
        <label>
          <input
            type={type}
            checked={other !== null}
            onChange={(e) => pickOther(e.currentTarget.checked)}
          />
          {labels.somethingElse}
        </label>
      )}
      {other !== null && (
        <input
          type="text"
          aria-label={labels.typeAnswer}
          placeholder={labels.typeAnswer}
          value={other}
          onChange={(e) => setOther(e.currentTarget.value)}
        />
      )}
      <div className="provisa-chat-actions">
        {mode === "yes_no" && other === null ? (
          <>
            <button type="button" className="provisa-chat-primary" onClick={() => onAnswer(true)}>
              {labels.yes}
            </button>
            <button type="button" onClick={() => onAnswer(false)}>
              {labels.no}
            </button>
            <button type="button" onClick={() => setOther("")}>
              {labels.somethingElse}
            </button>
          </>
        ) : (
          <button
            type="button"
            className="provisa-chat-primary"
            disabled={mode !== "multi" && (other === null ? picked.length === 0 : said === "")}
            onClick={submit}
          >
            {labels.submit}
          </button>
        )}
        <button type="button" onClick={() => onAnswer(null)}>
          {labels.close}
        </button>
      </div>
    </fieldset>
  );
}
