// Copyright (c) 2026 Kenneth Stott
// Canary: 2f86d0be-7a43-4c19-8e5d-90b3f1c6a72e
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// A command's result in the command's own template (REQ-2466), in Provisa's chat. The server serves
// the same page to any MCP client that supports MCP Apps; here the chat is that client. It answers
// the page's handshake, gives it the rows, follows its height, and does nothing else it may ask.

import { useEffect, useRef, useState } from "react";
import { Box } from "@mantine/core";
import { useTranslation } from "react-i18next";
import type { TemplateArtifact } from "../hooks/useMcpChat";

/** The tallest a result is drawn; a longer one scrolls in its own frame. */
const MAX_HEIGHT = 600;
const FIRST_HEIGHT = 150;

export function CommandResultView({ artifact }: { artifact: TemplateArtifact }) {
  const { t, i18n } = useTranslation();
  const frame = useRef<HTMLIFrameElement>(null);
  const [height, setHeight] = useState(FIRST_HEIGHT);
  const { rows } = artifact;
  useEffect(() => {
    const received = (event: MessageEvent) => {
      const page = frame.current?.contentWindow;
      if (!page || event.source !== page) return;
      const message = event.data as { id?: number; method?: string; params?: { height?: number } };
      const send = (answer: object) => page.postMessage({ jsonrpc: "2.0", ...answer }, "*");
      if (message.method === "ui/initialize") {
        send({
          id: message.id,
          result: {
            protocolVersion: "2026-01-26",
            hostInfo: { name: "provisa", version: "1" },
            hostCapabilities: {},
            hostContext: { locale: i18n.language },
          },
        });
      } else if (message.method === "ui/notifications/initialized") {
        send({
          method: "ui/notifications/tool-result",
          params: { content: [], structuredContent: { rows } },
        });
      } else if (message.method === "ui/notifications/size-changed") {
        setHeight(Math.min(Number(message.params?.height), MAX_HEIGHT));
      }
    };
    window.addEventListener("message", received);
    return () => window.removeEventListener("message", received);
  }, [rows, i18n.language]);
  return (
    <Box mt="xs">
      <iframe
        ref={frame}
        title={t("chatPanel.commandResult", { name: artifact.name })}
        // Scripts alone: the page is of no origin, so it reads nothing of Provisa's.
        sandbox="allow-scripts"
        srcDoc={artifact.html}
        style={{
          display: "block",
          width: "100%",
          height,
          border: "1px solid var(--mantine-color-default-border)",
          borderRadius: "var(--mantine-radius-sm)",
          background: "white",
        }}
        data-testid="chat-command-result"
      />
    </Box>
  );
}
