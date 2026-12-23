// Copyright (c) 2026 Kenneth Stott
// Canary: 99c31520-72ec-4dba-8d27-dffb7ce3dc7d
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2455: Polly's plan, shown with her answer: the steps she stated in plain words, each with its
// mark and, once it ended, its result or the reason it failed. A step still running when the turn
// ended (stopped, or it broke off) is shown as not finished. A plan seen live animates, its last tick
// included, which comes with the turn's end; one opened again later is still.

import { useState } from "react";
import { Text, VisuallyHidden } from "@mantine/core";
import { Check, Circle, CircleDashed, LoaderCircle, X } from "lucide-react";
import { useTranslation } from "react-i18next";
import type { ChatPlan as Plan } from "../hooks/useMcpChat";
import { WRAP } from "./chatWrap";
import "./ChatPlan.css";

const MARKS = {
  pending: Circle,
  running: LoaderCircle,
  done: Check,
  failed: X,
  unfinished: CircleDashed,
};

export function ChatPlan({ plan }: { plan: Plan }) {
  const { t } = useTranslation();
  const [animate] = useState(plan.live);
  const seen = new Map<string, number>();
  return (
    <ol
      className="chat-plan"
      data-testid="chat-plan"
      data-animate={animate}
      aria-label={t("chatPanel.plan.label")}
    >
      {plan.steps.map((step) => {
        // A step is its words, so one keeps its place in the page when others come or go; the
        // count tells apart two steps worded alike.
        const nth = seen.get(step.text) ?? 0;
        seen.set(step.text, nth + 1);
        const status = step.status === "running" && !plan.live ? "unfinished" : step.status;
        const Mark = MARKS[status];
        return (
          <li
            key={`${step.text}#${nth}`}
            className="chat-plan-step"
            data-testid="chat-plan-step"
            data-status={status}
            aria-atomic="true"
          >
            <Mark className="chat-plan-mark" size={14} aria-hidden="true" />
            <div className="chat-plan-words">
              <span style={WRAP}>{step.text}</span>{" "}
              <VisuallyHidden>{t(`chatPanel.plan.${status}`)}</VisuallyHidden>
              {step.result && (
                <Text
                  size="xs"
                  c={status === "failed" ? "red" : "dimmed"}
                  style={WRAP}
                  data-testid="chat-plan-result"
                >
                  {step.result}
                </Text>
              )}
            </div>
          </li>
        );
      })}
    </ol>
  );
}
