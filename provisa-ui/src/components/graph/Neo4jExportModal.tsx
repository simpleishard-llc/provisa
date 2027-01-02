// Copyright (c) 2026 Kenneth Stott
// Canary: 3f7b2a91-e4c8-4d2b-9f5e-1a6c3d8e7f04
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

import { useEffect, useRef, useState } from "react";
import {
  Alert,
  Button,
  Input,
  PasswordInput,
  SegmentedControl,
  Stack,
  Text,
  TextInput,
} from "@mantine/core";
import { Select } from "../Select";
import { ModalLayout } from "../modal/ModalLayout";
import { FormFooter } from "../form/FormLayout";
import { useTranslation } from "react-i18next";
import type { GNode, GEdge } from "./graph-model";
import { downloadBlob, exportToNeo4j, fetchCypherScript } from "./graph-export";
import type { KeptAsText, Neo4jAsker, Neo4jConnection, Neo4jSource } from "./graph-export";
import { notifySuccess } from "../../lib/notifySuccess";

/** A query a frame shows the answer of. */
export interface ExportableQuery {
  id: string;
  query: string;
}

type Exported = "drawn" | "query" | "session";

interface Neo4jExportModalProps {
  /** What the frames have drawn. */
  nodes: GNode[];
  edges: GEdge[];
  /** The frames' queries, newest first. */
  queries: ExportableQuery[];
  roleHeader: string | undefined;
  /** The domain filter's selection, or null for none. */
  domains: ReadonlySet<string> | null;
  onClose: () => void;
}

export function Neo4jExportModal({
  nodes,
  edges,
  queries,
  roleHeader,
  domains,
  onClose,
}: Neo4jExportModalProps) {
  const { t } = useTranslation();
  const [exported, setExported] = useState<Exported>("drawn");
  const [queryId, setQueryId] = useState<string | null>(queries[0]?.id ?? null);
  const query = queries.find((q) => q.id === queryId);
  // What stops the export in flight: its Cancel, and the dialog's closing.
  const running = useRef<AbortController | null>(null);
  useEffect(() => () => running.current?.abort(), []);
  const [url, setUrl] = useState("http://localhost:7474");
  const [database, setDatabase] = useState("neo4j");
  const [username, setUsername] = useState("neo4j");
  const [password, setPassword] = useState("");
  const [status, setStatus] = useState<"idle" | "scripting" | "exporting" | "done" | "error">(
    "idle",
  );
  const [message, setMessage] = useState("");

  const busy = status === "scripting" || status === "exporting";

  const source = (): Neo4jSource => {
    if (exported === "drawn") return { nodes, edges };
    if (exported === "session") return { read: "session" };
    if (!query) throw new Error("no query is chosen"); // "query" is offered only where there is one
    // REQ-352: its parameters' values, as the page sent them when it ran the query: none.
    return { read: "query", query: query.query, variables: {} };
  };

  const run = async (
    doing: "scripting" | "exporting",
    work: (asker: Neo4jAsker) => Promise<string>,
  ) => {
    const stop = new AbortController();
    running.current = stop;
    setStatus(doing);
    setMessage("");
    try {
      setMessage(await work({ roleHeader, domains, signal: stop.signal }));
      setStatus("done");
    } catch (e) {
      if (stop.signal.aborted) {
        setStatus("done");
        // An export may be stopped after its data reached Neo4j; a script goes nowhere.
        setMessage(
          t(`neo4jExportModal.${doing === "exporting" ? "exportCancelled" : "cancelled"}`),
        );
        return;
      }
      setStatus("error");
      setMessage(e instanceof Error ? e.message : String(e));
    }
  };

  // REQ-715: what Neo4j has no type for is written as its text, and is said.
  const keptAsText = (kept: KeptAsText[]) =>
    kept.length
      ? t("neo4jExportModal.keptAsText", {
          names: kept.map((k) => `${k.on}.${k.property}`).join(", "),
        })
      : "";

  const handleDownloadScript = () =>
    run("scripting", async (asker) => {
      const { script, kept_as_text } = await fetchCypherScript(source(), asker);
      downloadBlob(new Blob([script], { type: "text/plain" }), "graph.cypher");
      return keptAsText(kept_as_text);
    });

  const handleExportToServer = () =>
    run("exporting", async (asker) => {
      const conn: Neo4jConnection = { url, username, password, database };
      const result = await exportToNeo4j(source(), conn, asker);
      const imported = t("neo4jExportModal.statementsImported", { count: result.imported });
      const kept = keptAsText(result.kept_as_text);
      // REQ-2386: a clean export is a toast; one with something to say stays in place to be read.
      if (!result.errors.length && !kept) {
        notifySuccess(imported);
        return "";
      }
      const errors = result.errors.length
        ? t("neo4jExportModal.errorsSuffix", {
            count: result.errors.length,
            first: result.errors[0],
          })
        : "";
      return [`${imported}${errors}`, kept].filter(Boolean).join("\n");
    });

  return (
    <ModalLayout
      opened
      onClose={onClose}
      title={t("neo4jExportModal.title")}
      centered
      data-testid="neo4j-export-modal"
    >
      <Stack gap="md">
        <Input.Wrapper label={t("neo4jExportModal.what")}>
          {/* A block of its own, so the label sits above it as a field's does. */}
          <div>
            <SegmentedControl
              fullWidth
              value={exported}
              onChange={(v) => {
                setExported(v as Exported);
                setStatus("idle");
                setMessage("");
              }}
              disabled={busy}
              data={[
                { value: "drawn", label: t("neo4jExportModal.drawn") },
                {
                  value: "query",
                  label: t("neo4jExportModal.query"),
                  disabled: queries.length === 0,
                },
                { value: "session", label: t("neo4jExportModal.session") },
              ]}
              data-testid="neo4j-export-what"
            />
          </div>
        </Input.Wrapper>
        {exported === "query" && queries.length > 1 && (
          <Select
            label={t("neo4jExportModal.queryLabel")}
            data={queries.map((q) => ({ value: q.id, label: q.query }))}
            value={queryId}
            onChange={setQueryId}
            allowDeselect={false}
            disabled={busy}
            data-testid="neo4j-export-query"
          />
        )}
        <Text size="sm" c="dimmed" data-testid="neo4j-export-summary">
          {exported === "drawn"
            ? `${t("neo4jExportModal.nodeCount", { count: nodes.length })} · ${t("neo4jExportModal.edgeCount", { count: edges.length })}`
            : t(`neo4jExportModal.${exported}Hint`)}
        </Text>

        <Button
          variant="default"
          onClick={handleDownloadScript}
          loading={status === "scripting"}
          disabled={busy}
          data-testid="neo4j-download-script-btn"
        >
          {t("neo4jExportModal.downloadScript")}
        </Button>

        <Text size="sm" c="dimmed" ta="center">
          {t("neo4jExportModal.divider")}
        </Text>

        <TextInput
          label={t("neo4jExportModal.httpUrl")}
          value={url}
          onChange={(e) => setUrl(e.currentTarget.value)}
          placeholder="http://localhost:7474"
          data-testid="neo4j-url-input"
        />
        <TextInput
          label={t("neo4jExportModal.database")}
          value={database}
          onChange={(e) => setDatabase(e.currentTarget.value)}
          placeholder="neo4j"
          data-testid="neo4j-database-input"
        />
        <TextInput
          label={t("neo4jExportModal.username")}
          value={username}
          onChange={(e) => setUsername(e.currentTarget.value)}
          data-testid="neo4j-username-input"
        />
        <PasswordInput
          label={t("neo4jExportModal.password")}
          value={password}
          onChange={(e) => setPassword(e.currentTarget.value)}
          data-testid="neo4j-password-input"
        />

        {message && (
          <Alert
            color={status === "error" ? "red" : status === "done" ? "orange" : "blue"}
            data-testid="neo4j-export-message"
            style={{ whiteSpace: "pre-line", overflowWrap: "anywhere" }}
          >
            {message}
          </Alert>
        )}

        <FormFooter
          action={
            <Button
              onClick={handleExportToServer}
              loading={status === "exporting"}
              disabled={busy}
              data-testid="neo4j-export-btn"
            >
              {status === "exporting"
                ? t("neo4jExportModal.exporting")
                : t("neo4jExportModal.exportToServer")}
            </Button>
          }
        >
          {busy && exported !== "drawn" && (
            <Button
              variant="default"
              onClick={() => running.current?.abort()}
              data-testid="neo4j-cancel-btn"
            >
              {t("neo4jExportModal.cancel")}
            </Button>
          )}
          <Button variant="default" onClick={onClose} data-testid="neo4j-close-btn">
            {t("neo4jExportModal.close")}
          </Button>
        </FormFooter>
      </Stack>
    </ModalLayout>
  );
}
