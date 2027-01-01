// Copyright (c) 2026 SimpleIsHard LLC
// Canary: d6a901c5-9e3d-4dec-a7d7-cd4a9e8244cd
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2141 (amended 2026-12-07, CLASSES AND PROPERTIES SHOWN): what a term's role card and its page
// list, each name a link -- a Property's Classes; a Class's Properties, and the Classes it refers to
// and is referred to by. The card ends each list after CARD_LIMIT names with +N more, a link to the
// term's page, which lists them all.

import { useEffect, useState, type ReactNode } from "react";
import { useTranslation } from "react-i18next";
import { Alert, Anchor, Loader, Stack, Text } from "@mantine/core";
import { Link } from "react-router-dom";
import { fetchClassProperties, type ClassProperties, type TermRole } from "../../api/glossary";
import { entityHref, TERM_CLASS_SECTION } from "../../lib/entityHref";
import { servedColumnName } from "../../lib/servedNames";
import { EntityLink } from "../EntityLink";
import "./term-role-card.css";

/** How many names a card's list shows before +N more. */
export const CARD_LIMIT = 12;

/** The roles that have a card: a Concept is grounded in nothing, so it has neither list. */
export type ListedRole = Exclude<TermRole, "concept">;

interface Entry {
  key: string;
  name: ReactNode;
}

function NameList({
  title,
  none,
  entries,
  more,
  testId,
}: {
  title: string;
  /** What is said where there is nothing to list. */
  none: string;
  entries: Entry[];
  /** In a card: where the whole list is. */
  more?: string;
  testId: string;
}) {
  const { t } = useTranslation();
  const shown = more === undefined ? entries : entries.slice(0, CARD_LIMIT);
  const rest = entries.length - shown.length;
  return (
    <div data-testid={testId}>
      <Text size="xs" fw={600}>
        {title}
      </Text>
      {entries.length === 0 ? (
        <Text size="xs" c="dimmed">
          {none}
        </Text>
      ) : (
        <ul className="term-class-names">
          {shown.map((e) => (
            <li key={e.key}>{e.name}</li>
          ))}
          {more !== undefined && rest > 0 && (
            <li>
              <Anchor
                component={Link}
                to={more}
                inherit
                onClick={(e) => e.stopPropagation()}
                data-testid={`${testId}-more`}
              >
                {t("termClasses.more", { count: rest })}
              </Anchor>
            </li>
          )}
        </ul>
      )}
    </div>
  );
}

/** The lists of term ``termId``, read when this is mounted; ``card`` cuts each at CARD_LIMIT. */
export function TermClassLists({
  termId,
  role,
  card = false,
  testId,
}: {
  termId: number;
  role: ListedRole;
  card?: boolean;
  testId: string;
}) {
  const { t } = useTranslation();
  const [read, setRead] = useState<{ of: number; found?: ClassProperties; error?: string }>();
  useEffect(() => {
    let live = true;
    fetchClassProperties(termId)
      .then((found) => live && setRead({ of: termId, found }))
      .catch(
        (e) => live && setRead({ of: termId, error: e instanceof Error ? e.message : String(e) }),
      );
    return () => {
      live = false;
    };
  }, [termId]);

  if (read?.of === termId && read.error !== undefined)
    return (
      <Alert color="red" p="xs" data-testid={`${testId}-error`}>
        {read.error}
      </Alert>
    );
  if (read?.of !== termId || read.found === undefined)
    return <Loader size="xs" data-testid={`${testId}-loading`} />;

  const more = card ? entityHref("term", termId, undefined, TERM_CLASS_SECTION) : undefined;
  const terms = (found: { term_id: number; name: string }[]): Entry[] =>
    found.map((c) => ({
      key: String(c.term_id),
      name: (
        <EntityLink kind="term" id={c.term_id}>
          {c.name}
        </EntityLink>
      ),
    }));
  const { classes, properties, refers_to, referred_to_by } = read.found;
  if (role === "property")
    return (
      <NameList
        title={t("termClasses.classes")}
        none={t("termClasses.noClass")}
        entries={terms(classes)}
        more={more}
        testId={`${testId}-classes`}
      />
    );
  return (
    <Stack gap="xs">
      <NameList
        title={t("termClasses.properties")}
        none={t("termClasses.noProperties")}
        entries={properties.map((p) =>
          p.term_id !== null
            ? {
                key: `term:${p.term_id}`,
                name: (
                  <EntityLink kind="term" id={p.term_id}>
                    {p.name}
                  </EntityLink>
                ),
              }
            : {
                key: `${p.table_id}:${p.column_name}`,
                name: (
                  <EntityLink kind="column" id={p.column_name} table={p.table_id}>
                    {servedColumnName(p)}
                  </EntityLink>
                ),
              },
        )}
        more={more}
        testId={`${testId}-properties`}
      />
      <NameList
        title={t("termClasses.refersTo")}
        none={t("termClasses.noClass")}
        entries={terms(refers_to)}
        more={more}
        testId={`${testId}-refers-to`}
      />
      <NameList
        title={t("termClasses.referredToBy")}
        none={t("termClasses.noClass")}
        entries={terms(referred_to_by)}
        more={more}
        testId={`${testId}-referred-to-by`}
      />
    </Stack>
  );
}
