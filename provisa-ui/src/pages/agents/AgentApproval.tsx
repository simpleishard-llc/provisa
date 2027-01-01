// Copyright (c) 2026 Kenneth Stott
// Canary: 4a8c2e17-90b5-4d3f-b6e2-7c15f0a9d832
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2471: what a person approved the agent to do without asking, in their own words, given,
// edited and withdrawn here; the questions it left for them while they were away; and what it did
// by itself.

import { useEffect, useState } from "react";
import {
  Alert,
  Badge,
  Button,
  Code,
  Group,
  Indicator,
  Paper,
  Stack,
  Text,
  Textarea,
  Title,
  VisuallyHidden,
} from "@mantine/core";
import { ShieldCheck } from "lucide-react";
import { useTranslation } from "react-i18next";
import {
  answerAgentQuestion,
  fetchAgentApproval,
  giveAgentApproval,
  withdrawAgentApproval,
  type AgentApprovalState,
  type AgentOwnAction,
} from "../../api/agents";
import { FormField, FormFooter, FormLayout } from "../../components/form/FormLayout";
import { ModalLayout } from "../../components/modal/ModalLayout";
import { useRequiredFields } from "../../components/form/useRequiredFields";
import { RelativeTime } from "../../components/RelativeTime";
import { readable } from "./agentPage";

const COLOR: Record<AgentOwnAction["outcome"], string> = {
  running: "yellow",
  succeeded: "green",
  failed: "red",
  waiting: "blue",
  dismissed: "gray",
  said: "gray",
};

/** The change an action made or asks about, as it is run; null when it is withheld, so a waiting
 * question that is withheld offers no Do it: it would be approved unseen. */
function changeOf(action: AgentOwnAction): string | null {
  if (action.withheld) return null;
  if (action.command !== null) return `${action.command} ${JSON.stringify(action.arguments)}`;
  return action.statement;
}

export function AgentApproval({ name, busy }: { name: string; busy: boolean }) {
  const { t } = useTranslation();
  const [held, setHeld] = useState<AgentApprovalState | null>(null);
  const [opened, setOpened] = useState(false);
  const [draft, setDraft] = useState<string | null>(null);
  const [sending, setSending] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const refused = (e: unknown) => setError(e instanceof Error ? e.message : String(e));
  // Read again after each answer, which may have acted, asked, or been told an approval.
  useEffect(() => {
    if (busy) return;
    let live = true;
    fetchAgentApproval(name).then(
      (state) => live && setHeld(state),
      (e) => live && refused(e),
    );
    return () => {
      live = false;
    };
  }, [busy, name]);

  const send = async (call: () => Promise<AgentApprovalState>, then?: () => void) => {
    setSending(true);
    setError(null);
    try {
      setHeld(await call());
      then?.();
    } catch (e) {
      refused(e);
    } finally {
      setSending(false);
    }
  };

  const close = () => {
    setOpened(false);
    setDraft(null);
  };
  const agent = readable(name);
  const text = held?.approval?.text ?? "";
  const shown = draft ?? text;
  const required = useRequiredFields({ text: shown.trim() });
  const waiting = held?.actions.filter((a) => a.outcome === "waiting") ?? [];
  const done = held?.actions.filter((a) => a.outcome !== "waiting") ?? [];

  const row = (action: AgentOwnAction) => {
    const change = changeOf(action);
    return (
      <Paper key={action.id} withBorder p="sm" data-testid="agent-own-action">
        <Stack gap={6}>
          <Group justify="space-between" wrap="nowrap" align="flex-start">
            {action.withheld ? (
              <Text size="sm" c="dimmed" data-testid={`agent-withheld-${action.id}`}>
                {t("agents.withheld")}
              </Text>
            ) : (
              <Text size="sm">{action.says}</Text>
            )}
            <Badge variant="light" color={COLOR[action.outcome]} style={{ flexShrink: 0 }}>
              {t(`agents.outcome_${action.outcome}`)}
            </Badge>
          </Group>
          {change !== null && <Code block>{change}</Code>}
          {action.error !== null && (
            <Text size="sm" c="red">
              {action.error}
            </Text>
          )}
          {action.earlier !== null && (
            <>
              <Text size="sm">
                {t("agents.earlierRows", {
                  shown: action.earlier.rows.length,
                  total: action.earlier.total_rows,
                })}
              </Text>
              <Code block mah={160} style={{ overflow: "auto" }}>
                {action.earlier.rows.map((r) => JSON.stringify(r)).join("\n")}
              </Code>
            </>
          )}
          <Group justify="space-between">
            <Text size="xs" c="dimmed">
              <RelativeTime value={action.at} />
              {action.triggerId !== null &&
                ` · ${t("agents.byTrigger", { trigger: action.triggerId })}`}
            </Text>
            {action.outcome === "waiting" && (
              <Group gap="xs">
                <Button
                  size="compact-sm"
                  variant="default"
                  disabled={sending}
                  onClick={() => void send(() => answerAgentQuestion(name, action.id, false))}
                  data-testid="agent-question-dismiss"
                  data-changes="true"
                >
                  {t("agents.dismiss")}
                </Button>
                {change !== null && (
                  <Button
                    size="compact-sm"
                    disabled={sending}
                    onClick={() => void send(() => answerAgentQuestion(name, action.id, true))}
                    data-testid="agent-question-run"
                    data-changes="true"
                  >
                    {t("agents.doIt")}
                  </Button>
                )}
              </Group>
            )}
          </Group>
        </Stack>
      </Paper>
    );
  };

  return (
    <>
      <Indicator disabled={waiting.length === 0} size={8}>
        <Button
          size="xs"
          variant="default"
          leftSection={<ShieldCheck size={14} aria-hidden />}
          onClick={() => setOpened(true)}
          data-testid="agent-approval-open"
        >
          {t("agents.approval")}
          {waiting.length > 0 && (
            <VisuallyHidden component="span">
              , {t("agents.waitingCount", { count: waiting.length })}
            </VisuallyHidden>
          )}
        </Button>
      </Indicator>
      <ModalLayout
        opened={opened}
        onClose={close}
        title={t("agents.approvalTitle", { name: agent })}
        size="lg"
      >
        <Stack gap="md" data-testid="agent-approval">
          {error !== null && (
            <Alert color="red" data-testid="agent-approval-refused">
              {error}
            </Alert>
          )}
          <FormLayout>
            <FormField size="full" hint={t("agents.approvalHint")}>
              <Textarea
                label={t("agents.approvalLabel")}
                placeholder={t("agents.approvalPlaceholder")}
                value={shown}
                onChange={(e) => setDraft(e.currentTarget.value)}
                autosize
                minRows={3}
                maxRows={12}
                {...required.field("text")}
                data-testid="agent-approval-text"
              />
            </FormField>
          </FormLayout>
          <Text size="xs" c="dimmed">
            {held?.approval ? (
              <>
                {t("agents.approvalAs", { roles: held.approval.roles.join(", ") })} ·{" "}
                <RelativeTime value={held.approval.givenAt} />
              </>
            ) : (
              t("agents.approvalNone")
            )}
          </Text>
          <FormFooter
            onCancel={close}
            action={
              <Button
                disabled={sending}
                onClick={() => {
                  if (!required.validate()) return;
                  void send(
                    () => giveAgentApproval(name, shown),
                    () => setDraft(null),
                  );
                }}
                data-testid="agent-approval-save"
                data-changes="true"
              >
                {t("agents.approve")}
              </Button>
            }
          >
            {held?.approval && (
              <Button
                variant="default"
                disabled={sending}
                onClick={() =>
                  void send(
                    () => withdrawAgentApproval(name),
                    () => setDraft(null),
                  )
                }
                data-testid="agent-approval-withdraw"
                data-changes="true"
              >
                {t("agents.withdraw")}
              </Button>
            )}
          </FormFooter>
          {waiting.length > 0 && (
            <Stack gap="xs" data-testid="agent-waiting">
              <Title order={3} size="h5">
                {t("agents.waitingTitle")}
              </Title>
              {waiting.map(row)}
            </Stack>
          )}
          <Stack gap="xs" data-testid="agent-done">
            <Title order={3} size="h5">
              {t("agents.doneTitle")}
            </Title>
            {done.length === 0 ? (
              <Text size="sm" c="dimmed">
                {t("agents.doneNone")}
              </Text>
            ) : (
              done.map(row)
            )}
          </Stack>
        </Stack>
      </ModalLayout>
    </>
  );
}
