// Copyright (c) 2026 Kenneth Stott
// Canary: 3f7b2a91-e4c8-4d2b-9f5e-1a6c3d8e7f04
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

import { useState } from "react";
import { Alert, Button, PasswordInput, Stack, Text, TextInput } from "@mantine/core";
import { ModalLayout } from "../modal/ModalLayout";
import { FormFooter } from "../form/FormLayout";
import { useTranslation } from "react-i18next";
import type { GNode, GEdge } from "./graph-model";
import { downloadBlob, exportToNeo4j, fetchCypherScript } from "./graph-export";
import type { KeptAsText, Neo4jConnection } from "./graph-export";
import { notifySuccess } from "../../lib/notifySuccess";

interface Neo4jExportModalProps {
  nodes: GNode[];
  edges: GEdge[];
  onClose: () => void;
}

export function Neo4jExportModal({ nodes, edges, onClose }: Neo4jExportModalProps) {
  const { t } = useTranslation();
  const [url, setUrl] = useState("http://localhost:7474");
  const [database, setDatabase] = useState("neo4j");
  const [username, setUsername] = useState("neo4j");
  const [password, setPassword] = useState("");
  const [status, setStatus] = useState<"idle" | "scripting" | "exporting" | "done" | "error">(
    "idle",
  );
  const [message, setMessage] = useState("");

  const busy = status === "scripting" || status === "exporting";

  const run = async (doing: "scripting" | "exporting", work: () => Promise<string>) => {
    setStatus(doing);
    setMessage("");
    try {
      setMessage(await work());
      setStatus("done");
    } catch (e) {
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
    run("scripting", async () => {
      const { script, kept_as_text } = await fetchCypherScript(nodes, edges);
      downloadBlob(new Blob([script], { type: "text/plain" }), "graph.cypher");
      return keptAsText(kept_as_text);
    });

  const handleExportToServer = () =>
    run("exporting", async () => {
      const conn: Neo4jConnection = { url, username, password, database };
      const result = await exportToNeo4j(nodes, edges, conn);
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
        <Text size="sm" c="dimmed" data-testid="neo4j-export-summary">
          {t("neo4jExportModal.nodeCount", { count: nodes.length })} ·{" "}
          {t("neo4jExportModal.edgeCount", { count: edges.length })}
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
          <Button variant="default" onClick={onClose} data-testid="neo4j-close-btn">
            {t("neo4jExportModal.close")}
          </Button>
        </FormFooter>
      </Stack>
    </ModalLayout>
  );
}
