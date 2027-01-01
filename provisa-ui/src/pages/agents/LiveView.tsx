// Copyright (c) 2026 Kenneth Stott
// Canary: 15a4d48b-6fac-4c04-a762-5dd913dba3b7
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2465: the live view beside an agent's layout fields: the page the layout makes, with sample
// results.

import { Alert, Text, Title } from "@mantine/core";
import { useTranslation } from "react-i18next";
import { furtherValues } from "../../api/agents";
import { shownOnly } from "../../components/agent-widgets/pageValues";
import { AgentBlocks, askedWithin, useSuggestions } from "./AgentBlocks";
import { sampleVersion } from "./agentDraft";
import { openingTyped } from "./agentPage";
import type { Drawn, useDrawnPage } from "./useDrawnPage";

/** The blocks of the drawn page, with sample results and the questions it would start from. */
function LivePage({ drawn }: { drawn: Drawn }) {
  const { t } = useTranslation();
  const offer = {
    ...drawn.of,
    domains: [drawn.of.domainId, ...drawn.of.otherDomains],
    uri: "",
    mcpAddress: null,
    shipped: false,
  };
  const suggestions = useSuggestions(
    offer,
    drawn.page.layout,
    askedWithin({ offer, page: drawn.page, domains: null }),
  );
  const ask = furtherValues(drawn.page, drawn.contract);
  return (
    <AgentBlocks
      blocks={drawn.page.layout}
      of={{
        offer,
        page: drawn.page,
        ask,
        version: sampleVersion(drawn.contract, t("agents.sample")),
        made: { question: t("agents.sampleQuestion"), plan: undefined },
        changed: new Set(),
        onSeen: () => {},
        started: false,
        held: true,
        onAsk: () => {},
        typed: openingTyped(ask, null),
        onTyped: () => {},
        charts: null,
        onSetting: () => {},
        domains: null,
        onDomains: () => {},
        conversation: () => (
          <Text size="sm" c="dimmed" className="agent-live__chat">
            {t("agents.conversationHere")}
          </Text>
        ),
        suggestions,
        ...shownOnly(drawn.page.layout),
      }}
    />
  );
}

/** The page the layout makes, with sample results: a picture of it, nothing in it can be used. */
export function LiveView({ drawn, refused, waiting }: ReturnType<typeof useDrawnPage>) {
  const { t } = useTranslation();
  return (
    <section className="agent-live" aria-label={t("agents.liveView")} data-testid="agent-live-view">
      <Title order={5}>{t("agents.liveView")}</Title>
      {waiting && (
        <Text size="sm" c="dimmed" data-testid="agent-live-waiting">
          {t("agents.liveWaiting")}
        </Text>
      )}
      {!waiting && refused !== null && (
        <Alert color="yellow" data-testid="agent-live-refused">
          {refused}
        </Alert>
      )}
      {drawn !== null && (
        <div inert>
          {/* Its blocks start from their parameters, so a changed layout is drawn anew. */}
          <LivePage key={JSON.stringify(drawn.page)} drawn={drawn} />
        </div>
      )}
    </section>
  );
}
