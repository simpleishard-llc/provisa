// Copyright (c) 2026 Kenneth Stott
// Canary: bc2a084a-6d6a-4dc8-a575-62b9a4d35d39
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// A command's result in the command's own template (REQ-2466). The server serves the same page to
// any MCP client that supports MCP Apps; here the chat is that client. It answers the page's
// handshake, gives it the rows, follows its height, and does nothing else it may ask.

import { useEffect, useRef, useState, type CSSProperties } from "react";
import type { TemplateArtifact } from "./format.js";

/** The tallest a result is drawn; a longer one scrolls in its own frame. */
const MAX_HEIGHT = 600;
const FIRST_HEIGHT = 150;

export interface TemplateViewProps {
  artifact: TemplateArtifact;
  /** The frame's accessible name. */
  title: string;
  /** The language the page is told the person reads. */
  locale: string;
  className?: string;
  style?: CSSProperties;
}

export function TemplateView({ artifact, title, locale, className, style }: TemplateViewProps) {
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
            hostContext: { locale },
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
  }, [rows, locale]);
  return (
    <iframe
      ref={frame}
      title={title}
      // Scripts alone: the page is of no origin, so it reads nothing of the application's.
      sandbox="allow-scripts"
      srcDoc={artifact.html}
      className={className}
      style={{ ...style, height }}
      data-testid="chat-command-result"
    />
  );
}
