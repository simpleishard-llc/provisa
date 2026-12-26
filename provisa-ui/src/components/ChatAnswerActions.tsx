// Copyright (c) 2026 Kenneth Stott
// Canary: 2f9c4e7a-6b18-4d35-9a0e-c3d7b1e5f842
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2433, POLLY ANSWER ACTIONS: the buttons a query in one of Polly's answers adds to the message's
// floating bar (the one HoverBar, REQ-2431): Open in its editor, a new query tab on that language's
// page, held for its reader to run; and, while that editor is on screen, Insert at cursor, which
// puts the query in at the editor's cursor and never runs it. An answer holding several queries
// offers each in a menu behind the same two buttons.

import type { ReactNode } from "react";
import { useLocation, useNavigate } from "react-router-dom";
import { useTranslation } from "react-i18next";
import { ActionIcon, Menu } from "@mantine/core";
import { SquareArrowOutUpRight, TextCursorInput } from "lucide-react";
import { explorerHandoff } from "../lib/explorerHandoff";
import { useEditorInserter } from "../lib/editorInsert";
import { HOVER_BAR_ICON, HoverBarButton } from "./HoverBar";
import { Tip } from "./Tip";
import { POLLY_ATTR } from "./modal/pollyLayer";
import {
  QUERY_EDITORS,
  QUERY_LANGUAGE_NAMES,
  type AnswerQuery,
  type AnswerQueryLanguage,
} from "./chatQueries";

/** A query's first line, to tell it from the others in a menu. */
function firstLine(query: AnswerQuery): string {
  return query.text.trim().split("\n")[0];
}

export function ChatQueryActions({ queries }: { queries: AnswerQuery[] }) {
  const { t } = useTranslation();
  const navigate = useNavigate();
  const { pathname } = useLocation();
  // Only the editor of the page on screen takes an insert.
  const onScreen = (Object.keys(QUERY_EDITORS) as AnswerQueryLanguage[]).find(
    (language) => QUERY_EDITORS[language].route === pathname,
  );
  const insert = useEditorInserter(pathname);
  const insertable = insert === null ? [] : queries.filter((q) => q.language === onScreen);

  const open = (query: AnswerQuery) => {
    const { route, stateKey } = QUERY_EDITORS[query.language];
    navigate(route, { state: explorerHandoff(route, { [stateKey]: query.text }, "answer") });
  };

  const openLabel = (query: AnswerQuery) =>
    t("chatPanel.openInEditor", { language: QUERY_LANGUAGE_NAMES[query.language] });
  const insertLabel = t("chatPanel.insertAtCursor");
  const openIcon = <SquareArrowOutUpRight size={HOVER_BAR_ICON} />;
  const insertIcon = <TextCursorInput size={HOVER_BAR_ICON} />;

  return (
    <>
      {queries.length === 1 ? (
        <HoverBarButton
          label={openLabel(queries[0])}
          icon={openIcon}
          onClick={() => open(queries[0])}
          testId="chat-message-open-query"
        />
      ) : (
        <QueryMenu
          label={t("chatPanel.openQuery")}
          icon={openIcon}
          testId="chat-message-open-query"
          queries={queries}
          itemLabel={openLabel}
          onPick={open}
        />
      )}
      {insert !== null &&
        insertable.length > 0 &&
        (insertable.length === 1 ? (
          <HoverBarButton
            label={insertLabel}
            icon={insertIcon}
            onClick={() => insert(insertable[0].text)}
            testId="chat-message-insert-query"
          />
        ) : (
          <QueryMenu
            label={insertLabel}
            icon={insertIcon}
            testId="chat-message-insert-query"
            queries={insertable}
            itemLabel={() => insertLabel}
            onPick={(query) => insert(query.text)}
          />
        ))}
    </>
  );
}

function QueryMenu({
  label,
  icon,
  testId,
  queries,
  itemLabel,
  onPick,
}: {
  label: string;
  icon: ReactNode;
  testId: string;
  queries: AnswerQuery[];
  itemLabel: (query: AnswerQuery) => string;
  onPick: (query: AnswerQuery) => void;
}) {
  return (
    <Menu position="bottom-end" withinPortal>
      {/* HoverBarButton's look; the menu's target takes the ref its button needs. */}
      <Menu.Target>
        <Tip text={label} named>
          <ActionIcon
            type="button"
            variant="subtle"
            className="quiet-icon-btn"
            aria-label={label}
            data-testid={testId}
          >
            {icon}
          </ActionIcon>
        </Tip>
      </Menu.Target>
      {/* Portaled out of Polly's panel, so it carries her attribute: a click in it is hers, never
          counted against a dialog open beneath her (REQ-2277). */}
      <Menu.Dropdown {...{ [POLLY_ATTR]: "answer-query-menu" }}>
        {queries.map((query, i) => (
          <Menu.Item
            key={i}
            onClick={() => onPick(query)}
            data-testid={`${testId}-item`}
            aria-label={`${itemLabel(query)}: ${firstLine(query)}`}
          >
            {itemLabel(query)}: <code>{firstLine(query)}</code>
          </Menu.Item>
        ))}
      </Menu.Dropdown>
    </Menu>
  );
}
