// Copyright (c) 2026 Kenneth Stott
// Canary: e70753ff-624b-44bd-9217-e991ae776632
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2427 (5): how the answer was reached, as the NL job recorded it: the tables used, the joins
// followed, the ontology terms used (REQ-2473), what was sent to the model and the row security
// applied for the reader's role.

import type { ReactNode } from "react";
import { Code, Paper, Stack, Text } from "@mantine/core";
import { useTranslation } from "react-i18next";
import type { NlHowAnswered } from "../../api/admin";

function Fact({ label, testId, children }: { label: string; testId: string; children: ReactNode }) {
  return (
    <div data-testid={testId}>
      <Text component="dt" size="xs" c="dimmed">
        {label}
      </Text>
      <Stack component="dd" gap={2} m={0} className="nl-how__fact">
        {children}
      </Stack>
    </div>
  );
}

export function HowAnswered({ how }: { how: NlHowAnswered }) {
  const { t, i18n } = useTranslation();
  const { tables, joins, terms, model_input: sent, row_security: security } = how;
  const list = (names: string[]) => new Intl.ListFormat(i18n.language).format(names);
  const role = list(security.roles);
  return (
    <Paper
      component="aside"
      withBorder
      radius="md"
      px="md"
      py="sm"
      className="nl-how"
      aria-labelledby="nl-how-title"
      data-testid="nl-how"
    >
      <Text component="h4" id="nl-how-title" size="sm" fw={600} m={0} mb="xs">
        {t("nlPage.howTitle")}
      </Text>
      <Stack component="dl" gap="xs" m={0}>
        {(terms.length > 0 || how.by_name_only) && (
          <Fact label={t("nlPage.howTerms")} testId="nl-how-terms">
            {terms.map((term, i) => (
              <div key={i}>
                <Text size="sm">
                  <Text span fw={600} inherit>
                    {term.name}
                  </Text>
                  {term.status === "draft" && ` (${t("nlPage.howTermProposed")})`}
                  {term.definition !== null && `: ${term.definition}`}
                </Text>
                {term.same_as.length > 0 && (
                  <Text size="xs" c="dimmed">
                    {t("nlPage.howTermSame", { names: list(term.same_as) })}
                  </Text>
                )}
                {term.narrower.length > 0 && (
                  <Text size="xs" c="dimmed">
                    {t("nlPage.howTermNarrower", { names: list(term.narrower) })}
                  </Text>
                )}
                {term.tables.length > 0 && (
                  <Text size="xs" c="dimmed">
                    {t("nlPage.howTermTables", { tables: list(term.tables) })}
                  </Text>
                )}
              </div>
            ))}
            {how.by_name_only && <Text size="sm">{t("nlPage.howTermsByName")}</Text>}
          </Fact>
        )}
        <Fact label={t("nlPage.howTables")} testId="nl-how-tables">
          <Text size="sm">{tables.length > 0 ? list(tables) : t("nlPage.howNone")}</Text>
        </Fact>
        <Fact label={t("nlPage.howJoins")} testId="nl-how-joins">
          {joins.length === 0 && <Text size="sm">{t("nlPage.howNone")}</Text>}
          {joins.map(({ left, right }, i) => (
            <Text key={i} size="sm">
              {left.column !== null && right.column !== null
                ? `${left.table}.${left.column} = ${right.table}.${right.column}`
                : t("nlPage.howJoinOther", { left: left.table, right: right.table })}
            </Text>
          ))}
        </Fact>
        <Fact label={t("nlPage.howSent")} testId="nl-how-sent">
          <Text size="sm">{t("nlPage.howSentNames", { count: sent.tables_named })}</Text>
          {sent.tables_described > 0 && (
            <Text size="sm">{t("nlPage.howSentSchema", { count: sent.tables_described })}</Text>
          )}
          {sent.terms > 0 && (
            <Text size="sm">{t("nlPage.howSentTerms", { count: sent.terms })}</Text>
          )}
          {sent.passages > 0 && (
            <Text size="sm">{t("nlPage.howSentPassages", { count: sent.passages })}</Text>
          )}
          {sent.attempts > 1 && (
            <Text size="sm">{t("nlPage.howSentErrors", { count: sent.attempts - 1 })}</Text>
          )}
          <Text size="sm">
            {t(sent.run_errors > 0 ? "nlPage.howSentRunError" : "nlPage.howSentNoRows")}
          </Text>
        </Fact>
        <Fact label={t("nlPage.howSecurity")} testId="nl-how-security">
          <Text size="sm">
            {!security.applied
              ? t("nlPage.howNoRules", { role })
              : security.tables.length === 0
                ? t("nlPage.howRules", { role })
                : t("nlPage.howRulesOn", {
                    role,
                    tables: list(security.tables.map(({ table }) => table)),
                  })}
          </Text>
          {security.tables.map(
            ({ table, rule }) =>
              rule !== null && (
                <Code key={table} block className="nl-how__rule">
                  {`${table}: ${rule}`}
                </Code>
              ),
          )}
        </Fact>
      </Stack>
    </Paper>
  );
}
