// Copyright (c) 2026 Kenneth Stott
// Canary: 6e03b8f4-2d91-4a7c-b5e8-0f4c1d9a7e22
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2465: a conversation answer can be put on the agent's page, by whoever may change the agent,
// as one of its results: it opens on the rows of the query it came from, read with the reader's own
// rights, and a message changes it with the others. An answer whose query the person is not shown
// offers nothing.

import { useState } from "react";
import { Button, Group, Text } from "@mantine/core";
import { LayoutDashboard } from "lucide-react";
import { useTranslation } from "react-i18next";
import { addAnswerToPage } from "../../api/agents";
import { readable } from "../../pages/agents/agentPage";
import type { AnswerQuery } from "./pageValues";

export function AddToPage({
  agent,
  question,
  offered,
  onAdded,
}: {
  agent: string;
  /** What the answer was asked. */
  question: string;
  offered: AnswerQuery[];
  onAdded: () => void;
}) {
  const { t } = useTranslation();
  const [said, setSaid] = useState<{ ok: boolean; text: string } | null>(null);
  const [adding, setAdding] = useState(false);
  if (offered.length === 0) return null;
  // A query that made no result is named by its place among those.
  let unnamed = 0;
  const named = offered.map(({ result, sql }) => ({
    result,
    sql,
    id: result === null ? `query-${++unnamed}` : result,
    name: result === null ? t("agents.queryNumber", { n: unnamed }) : readable(result),
  }));
  const add = async (widget: "chart" | "table", { sql, result }: AnswerQuery) => {
    setAdding(true);
    try {
      await addAnswerToPage(agent, { widget, sql, question, result });
      setSaid({ ok: true, text: t("agents.addedToPage") });
      onAdded();
    } catch (e) {
      setSaid({ ok: false, text: e instanceof Error ? e.message : String(e) });
    } finally {
      setAdding(false);
    }
  };
  return (
    <Group gap="xs" data-testid="agent-add-to-page">
      {named.map(({ id, name, sql, result }) =>
        (["chart", "table"] as const).map((widget) => (
          <Button
            data-changes="true"
            key={`${id}-${widget}`}
            size="compact-xs"
            variant="subtle"
            leftSection={<LayoutDashboard size={12} aria-hidden />}
            disabled={adding}
            onClick={() => void add(widget, { sql, result })}
            data-testid={`agent-add-${id}-${widget}`}
          >
            {t(widget === "chart" ? "agents.addChartToPage" : "agents.addTableToPage", {
              result: name,
            })}
          </Button>
        )),
      )}
      {said !== null && (
        <Text size="xs" c={said.ok ? "dimmed" : "red"} role="status">
          {said.text}
        </Text>
      )}
    </Group>
  );
}
