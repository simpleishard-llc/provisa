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
// REQ-2470: parts worked on at the same time are steps too, each with its own time, which counts
// while it runs, and what it came to under it.

import { useEffect, useState } from "react";
import { Text, VisuallyHidden } from "@mantine/core";
import { Check, Circle, CircleDashed, LoaderCircle, X } from "lucide-react";
import { useTranslation } from "react-i18next";
import type { ChatPlan as Plan, ChatPlanStep } from "../hooks/useMcpChat";
import { WRAP } from "./chatWrap";
import "./ChatPlan.css";

const MARKS = {
  pending: Circle,
  running: LoaderCircle,
  done: Check,
  failed: X,
  unfinished: CircleDashed,
};

const inSeconds = (seconds: number, language: string) =>
  new Intl.NumberFormat(language, {
    style: "unit",
    unit: "second",
    unitDisplay: "short",
    maximumFractionDigits: seconds < 10 ? 2 : 0,
  }).format(seconds);

/** How long a running part has run, from when it is first shown running; nothing in its first
 *  second. Not read out: a screen reader would be told every second. */
function Elapsed() {
  const { i18n } = useTranslation();
  const [began] = useState(() => Date.now());
  const [now, setNow] = useState(began);
  useEffect(() => {
    const timer = setInterval(() => setNow(Date.now()), 1000);
    return () => clearInterval(timer);
  }, []);
  const seconds = Math.floor((now - began) / 1000);
  if (seconds < 1) return null;
  return <span aria-hidden="true">{inSeconds(seconds, i18n.language)}</span>;
}

/** The time of a step the server times: counting while it runs, what it took once it ended. */
function StepTime({ step, status }: { step: ChatPlanStep; status: string }) {
  const { i18n } = useTranslation();
  if (step.seconds === undefined || status === "unfinished") return null;
  return (
    <Text size="xs" c="dimmed" className="chat-plan-time" data-testid="chat-plan-time">
      {status === "running" ? <Elapsed /> : inSeconds(step.seconds, i18n.language)}
    </Text>
  );
}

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
        const result =
          step.result ??
          (step.rows === undefined
            ? undefined
            : t("sqlResultsPanel.rowCount", { count: step.rows }));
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
              {result && (
                <Text
                  size="xs"
                  c={status === "failed" ? "red" : "dimmed"}
                  style={WRAP}
                  data-testid="chat-plan-result"
                >
                  {result}
                </Text>
              )}
            </div>
            <StepTime step={step} status={status} />
          </li>
        );
      })}
    </ol>
  );
}
