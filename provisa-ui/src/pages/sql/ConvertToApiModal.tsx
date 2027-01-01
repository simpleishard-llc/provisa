// Copyright (c) 2026 Kenneth Stott
// Canary: be152771-bba1-41dd-9822-7dbc0761b951
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2377: the SQL explorer's Convert to API answer: the editor's statement on each other API,
// a tab per surface. A surface with an equivalent shows it and a link that opens it in that
// surface's explorer; one with none says why, and which part of the statement has none when a
// part is to blame. A JSON:API request that is only the first page says how to read the rest.

import { useEffect, useState } from "react";
import { useTranslation } from "react-i18next";
import { useNavigate } from "react-router-dom";
import { Alert, Button, Code, Group, Loader, Tabs, Text, Title } from "@mantine/core";
import { ExternalLink } from "lucide-react";
import { convertSql, type MissingRelationship } from "../../api/admin";
import { FormFooter } from "../../components/form/FormLayout";
import { ModalLayout } from "../../components/modal/ModalLayout";
import { GLYPH } from "../../components/relationships/queryGlyphs";
import { useCapability } from "../../hooks/useCapability";
import { CreateMissingRelationships, type Created } from "./CreateMissingRelationships";
import {
  convertedLinks,
  type Converted,
  type ConvertSurface,
  type FirstPage,
} from "./convertLinks";

const CODE_STYLE = { whiteSpace: "pre-wrap", wordBreak: "break-word" } as const;

type Answer =
  | { kind: "loading" }
  | { kind: "error"; message: string }
  | {
      kind: "done";
      converted: Converted[];
      /** REQ-2377: the relationships all that refuses the statement's GraphQL is the lack of. */
      missing: MissingRelationship[];
      /** Why GraphQL refuses it, which each surface served from it says too. */
      refused: string | null;
    };

export function ConvertToApiModal({
  opened,
  onClose,
  sql,
  role,
}: {
  opened: boolean;
  onClose: () => void;
  /** The statement to convert: the editor's text when the button was pressed. The modal is
   *  mounted for one statement and converts it once, and again once it is given a relationship
   *  it lacked. */
  sql: string;
  role: string;
}) {
  const { t, i18n } = useTranslation();
  const navigate = useNavigate();
  const chats = useCapability("chat");
  const [answer, setAnswer] = useState<Answer>({ kind: "loading" });
  const [tab, setTab] = useState<ConvertSurface>("graphql");

  // How many times relationships were made for the statement: each has it converted again.
  const [made, setMade] = useState(0);
  const [creating, setCreating] = useState(false);
  // The relationships asked for, which are not offered again.
  const [requested, setRequested] = useState<Created["requested"]>([]);

  // One conversion per mount, and one more each time a relationship it lacked is made: the editor
  // mounts the modal for the statement it converts.
  useEffect(() => {
    let live = true;
    convertSql(sql, role)
      .then((conversion) => {
        if (!live) return;
        const mcpAsk = (tool: string, args: string) => t("commandQuery.mcpAsk", { tool, args });
        setAnswer({
          kind: "done",
          // REQ-2469: the MCP chat is offered to a holder of the chat right.
          converted: convertedLinks(conversion, mcpAsk).filter((c) => c.surface !== "mcp" || chats),
          missing: conversion.graphql.missing,
          refused: conversion.graphql.reason,
        });
      })
      .catch((e: unknown) => {
        if (live) setAnswer({ kind: "error", message: e instanceof Error ? e.message : String(e) });
      });
    return () => {
      live = false;
    };
  }, [sql, role, t, chats, made]);

  const asked = new Set(requested.map((r) => JSON.stringify(r.missing)));
  const offered =
    answer.kind === "done" ? answer.missing.filter((m) => !asked.has(JSON.stringify(m))) : [];
  const created = (outcome: Created) => {
    setCreating(false);
    setRequested([...requested, ...outcome.requested]);
    if (outcome.made === 0) return;
    setAnswer({ kind: "loading" });
    setMade(made + 1);
  };

  const surfaceName = (s: ConvertSurface) => t(`relationshipRow.queryLinks.surfaces.${s}`);
  const firstPage = ({ rows, limit, linked }: FirstPage) => {
    const n = (count: number) => count.toLocaleString(i18n.language);
    if (limit === null) {
      const said = linked ? "sqlConvert.firstPage" : "sqlConvert.firstGroups";
      return t(said, { rows: n(rows) });
    }
    const said = linked ? "sqlConvert.firstPageOfLimit" : "sqlConvert.firstGroupsOfLimit";
    return t(said, { rows: n(rows), limit: n(limit) });
  };
  const inView =
    answer.kind === "done" ? answer.converted.find((c) => c.surface === tab) : undefined;
  // Where the tab in view says what a relationship would answer.
  const lacking =
    answer.kind === "done" &&
    offered.length > 0 &&
    inView !== undefined &&
    "reason" in inView &&
    inView.reason === answer.refused;
  const shown = inView !== undefined && "text" in inView ? inView : undefined;

  return (
    <ModalLayout
      opened={opened}
      onClose={onClose}
      title={
        <Title order={4} component="span">
          {t("sqlConvert.title")}
        </Title>
      }
      size="xl"
      data-testid="sql-convert-modal"
    >
      {answer.kind === "loading" && (
        <Group gap="xs" role="status">
          <Loader size="xs" />
          <Text size="sm">{t("sqlConvert.converting")}</Text>
        </Group>
      )}
      {answer.kind === "error" && (
        <Alert color="red" role="alert" data-testid="sql-convert-error">
          {answer.message}
        </Alert>
      )}
      {creating && <CreateMissingRelationships missing={offered} onDone={created} />}
      {!creating &&
        requested.map((r) => (
          <Alert
            key={JSON.stringify(r.missing)}
            color="blue"
            mb="sm"
            role="status"
            data-testid="sql-convert-requested"
          >
            {r.said}
          </Alert>
        ))}
      {answer.kind === "done" && !creating && (
        <Tabs value={tab} onChange={(v) => v && setTab(v as ConvertSurface)}>
          <Tabs.List>
            {answer.converted.map((c) => (
              <Tabs.Tab
                key={c.surface}
                value={c.surface}
                leftSection={GLYPH[c.surface]}
                data-testid={`sql-convert-tab-${c.surface}`}
                c={"text" in c ? undefined : "dimmed"}
              >
                {surfaceName(c.surface)}
              </Tabs.Tab>
            ))}
          </Tabs.List>
          {answer.converted.map((c) => (
            <Tabs.Panel key={c.surface} value={c.surface} pt="sm">
              {"text" in c ? (
                <>
                  <Code block style={CODE_STYLE} data-testid={`sql-convert-query-${c.surface}`}>
                    {c.text}
                  </Code>
                  {c.firstPage && (
                    <Text size="sm" mt="xs" data-testid={`sql-convert-first-page-${c.surface}`}>
                      {firstPage(c.firstPage)}
                    </Text>
                  )}
                </>
              ) : (
                <Alert color="gray" data-testid={`sql-convert-none-${c.surface}`}>
                  <Text size="sm">
                    {t(c.clause === null ? "sqlConvert.none" : "sqlConvert.noEquivalent", {
                      surface: surfaceName(c.surface),
                    })}
                  </Text>
                  {c.clause !== null && (
                    <Code block style={CODE_STYLE} mt="xs">
                      {c.clause}
                    </Code>
                  )}
                  <Text size="sm" mt="xs">
                    {c.reason}
                  </Text>
                </Alert>
              )}
            </Tabs.Panel>
          ))}
        </Tabs>
      )}
      {/* REQ-1968: the dialog's action row, at the start of its button bar: the open link of the
          tab in view, when that surface has an equivalent, or what gives it one. */}
      {lacking && !creating && (
        <FormFooter
          action={
            <Button
              data-testid={`sql-convert-create-${inView.surface}`}
              onClick={() => setCreating(true)}
            >
              {t("sqlConvert.createRelationship", { count: offered.length })}
            </Button>
          }
        />
      )}
      {shown !== undefined && !creating && (
        <FormFooter
          action={
            <Button
              leftSection={<ExternalLink size={14} />}
              data-testid={`sql-convert-open-${shown.surface}`}
              onClick={() => {
                onClose();
                navigate(shown.link.to, { state: shown.link.state });
              }}
            >
              {t("sqlConvert.open", { surface: surfaceName(shown.surface) })}
            </Button>
          }
        />
      )}
    </ModalLayout>
  );
}
