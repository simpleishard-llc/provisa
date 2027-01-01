// Copyright (c) 2026 Kenneth Stott
// Canary: e9c365a7-fb0e-484a-84dc-43979ee8097b
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2465, REQ-2427: the queries the results came from, one tab a language, each saying whether its
// query is there, with the query, its own answer, and its copy and open buttons. A result a query
// was generated for has one in each language; any other has the statement its tool ran, which is SQL.

import { useState } from "react";
import { Button, Group, Paper, Stack, Text, VisuallyHidden } from "@mantine/core";
import { Check, Minus } from "lucide-react";
import { useTranslation } from "react-i18next";
import { useNavigate } from "react-router-dom";
import { CopyButton } from "../../components/CopyButton";
import { ResultPanel } from "../../components/explore/ResultPanel";
import { HelpBubble } from "../../components/HelpBubble";
import type { MadeDetail, ResultsVersion } from "../../hooks/useMcpChat";
import { getStored, setStored } from "../../lib/browserStorage";
import { explorerHandoff } from "../../lib/explorerHandoff";
import { NOT_APPLICABLE, TARGETS, type Target } from "../nl/answer";
import { ResultTable, type MadeBy } from "../nl/ResultTable";
import type { BlockProps } from "./AgentBlocks";
import { readable } from "./agentPage";
import { EXPLORER_ROUTES, LANGUAGE_NAMES } from "./languages";

const LANGUAGE_KEY = "nl-language";

interface Asked {
  /** The results it is of. */
  of: string[];
  queries: MadeDetail["queries"];
}

/** What was asked for the results, each step once however many results came from it. */
function askedFor(version: ResultsVersion): Asked[] {
  const asked = new Map<string, Asked>();
  for (const [name, { made_by: by }] of Object.entries(version.results)) {
    if (!by) continue;
    const before = asked.get(by.call);
    if (before) before.of.push(name);
    else if (by.detail) asked.set(by.call, { of: [name], queries: by.detail.queries });
    else if (by.statement !== null)
      asked.set(by.call, {
        of: [name],
        queries: { sql: { query: by.statement, error: null, result: null } },
      });
  }
  return [...asked.values()];
}

function OneQuery({
  asked,
  language,
  named,
  copy,
  open,
}: {
  asked: Asked;
  language: Target;
  /** Whether it says which results it is of: only where there are several. */
  named: boolean;
  copy: boolean;
  open: boolean;
}) {
  const { t } = useTranslation();
  const navigate = useNavigate();
  const made = asked.queries[language];
  const label = LANGUAGE_NAMES[language];
  const { path, stateKey } = EXPLORER_ROUTES[language];
  const query = made?.query ?? null;
  return (
    <Stack gap="xs">
      <Group gap="xs">
        {named && (
          <Text size="sm" fw={600}>
            {asked.of.map(readable).join(", ")}
          </Text>
        )}
        {query !== null && (
          <Group gap="xs" ms="auto">
            {copy && (
              <CopyButton
                text={query}
                size={14}
                hint={t("nlPage.copyQuery", { label })}
                testId={`agent-copy-${language}`}
              />
            )}
            {open && (
              <HelpBubble
                title={t("nlPage.openIn", { label })}
                paragraphs={[t("nlPage.openInExplorerHelp", { label })]}
                ariaLabel={t("nlPage.openInExplorer", { label })}
                testId={`agent-open-help-${language}`}
                target={
                  <Button
                    size="compact-sm"
                    variant="light"
                    onClick={() =>
                      navigate(path, { state: explorerHandoff(path, { [stateKey]: query }, null) })
                    }
                    data-testid={`agent-open-${language}`}
                  >
                    {t("nlPage.openIn", { label })}
                  </Button>
                }
              />
            )}
          </Group>
        )}
      </Group>
      {made === undefined && (
        <Text size="sm" c="dimmed">
          {t("agents.noQueries", { language: label })}
        </Text>
      )}
      {made?.error === NOT_APPLICABLE ? (
        <Text size="sm" c="dimmed">
          {t("nlPage.notApplicable")}
        </Text>
      ) : (
        made?.error && (
          <Text size="sm" c="red">
            {made.error}
          </Text>
        )
      )}
      {query !== null && (
        <Text component="pre" size="sm" className="nl-query">
          {query}
        </Text>
      )}
      {query !== null && made?.result != null && (
        <ResultTable
          result={made.result}
          // The rows say themselves whether they were cut (capped_rows).
          madeBy={{
            statement: query,
            ...(made.result as Pick<MadeBy, "total_rows" | "truncated">),
          }}
        />
      )}
    </Stack>
  );
}

export function QueriesOf({
  block,
  version,
}: Pick<BlockProps, "block"> & { version: ResultsVersion }) {
  const { t } = useTranslation();
  // The language the reader chose, kept across visits; without one, the first that is ready opens.
  const [chosen, setChosen] = useState(() => getStored(LANGUAGE_KEY));
  const asked = askedFor(version);
  const allowed = block.parameters.languages as string[];
  const shown = TARGETS.filter(
    (l) => allowed.includes(l) && asked.some(({ queries }) => l in queries),
  );
  if (shown.length === 0)
    return (
      <Text size="sm" c="dimmed">
        {t("agents.noQueries", { language: allowed.map((l) => LANGUAGE_NAMES[l]).join(", ") })}
      </Text>
    );
  const ready = (l: Target) => asked.some(({ queries }) => queries[l]?.query);
  const open = shown.find((l) => l === chosen) ?? shown.find(ready) ?? shown[0];
  return (
    <Paper withBorder radius="md" className="nl-queries">
      <ResultPanel
        testId="agent-queries-panel"
        views={shown.map((l) => ({
          value: l,
          testId: `agent-query-tab-${l}`,
          icon: (
            <span
              className="nl-tab-state"
              data-testid={`agent-query-state-${l}`}
              data-state={ready(l) ? "ready" : "unavailable"}
            >
              {ready(l) ? (
                <Check size={14} color="var(--mantine-color-green-6)" aria-hidden />
              ) : (
                <Minus size={14} color="var(--mantine-color-dimmed)" aria-hidden />
              )}
            </span>
          ),
          label: (
            <>
              {LANGUAGE_NAMES[l]}
              <VisuallyHidden component="span">
                , {t(ready(l) ? "nlPage.stateReady" : "nlPage.stateUnavailable")}
              </VisuallyHidden>
            </>
          ),
        }))}
        view={open}
        onViewChange={(l) => {
          setChosen(l);
          setStored(LANGUAGE_KEY, l);
        }}
      >
        <Stack gap="md" p="md" data-testid={`agent-query-${open}`}>
          {asked.map((a) => (
            <OneQuery
              key={a.of.join()}
              asked={a}
              language={open}
              named={asked.length > 1}
              copy={block.parameters.copy === true}
              open={block.parameters.open === true}
            />
          ))}
        </Stack>
      </ResultPanel>
    </Paper>
  );
}
