// Copyright (c) 2026 Kenneth Stott
// Canary: 7d1c4a92-5e3b-4f08-a6d7-2b9e0c13f845
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

import { useCallback, useMemo, useRef, useState, type ReactNode } from "react";
import { fetchMcpChatStatus } from "../api/mcpChat";
import {
  PollyContext,
  type InlineAsk,
  type InlineAskRequest,
  type PollyExchange,
} from "./pollyState";

export function PollyProvider({ children }: { children: ReactNode }) {
  const [open, setOpen] = useState(false);
  // REQ-1804: checked before opening the panel — an unconfigured LLM shows an explanatory modal at
  // the button instead of an open panel that only reveals the problem after the user has already
  // typed and sent a message.
  const [checkingConfig, setCheckingConfig] = useState(false);
  // REQ-2436: the inline entries are shown only on a configured model, read for who holds the chat
  // right (InlinePollyStatus, beside her panel).
  const [configured, setConfigured] = useState<boolean | null>(null);
  const [unconfiguredReason, setUnconfiguredReason] = useState<string | null>(null);
  const openPolly = useCallback(async () => {
    setCheckingConfig(true);
    try {
      const status = await fetchMcpChatStatus();
      if (status.configured) {
        setOpen(true);
      } else {
        setUnconfiguredReason(status.reason || "no vendor or credential is configured");
      }
    } catch {
      // The status check itself failed (network/server error) — open anyway and let the chat's
      // own error handling surface it, rather than blocking the toggle on a second failure mode.
      setOpen(true);
    } finally {
      setCheckingConfig(false);
    }
  }, []);
  const closePolly = useCallback(() => setOpen(false), []);
  const [shownExchange, setShownExchange] = useState<{
    id: number;
    exchange: PollyExchange;
  } | null>(null);
  const showExchange = useCallback((exchange: PollyExchange) => {
    setShownExchange((prev) => ({ id: (prev?.id ?? 0) + 1, exchange }));
    setOpen(true);
  }, []);
  const [inlineAsk, setInlineAsk] = useState<InlineAsk | null>(null);
  // Numbered across the session: each ask's question is found by its number in the conversation.
  const askSeq = useRef(0);
  const askInline = useCallback((ask: InlineAskRequest) => {
    askSeq.current += 1;
    setInlineAsk({ ...ask, id: askSeq.current });
  }, []);
  const closeInline = useCallback(() => setInlineAsk(null), []);
  const value = useMemo(
    () => ({
      open,
      checkingConfig,
      unconfiguredReason,
      setUnconfiguredReason,
      openPolly,
      closePolly,
      showExchange,
      shownExchange,
      configured,
      setConfigured,
      askInline,
      inlineAsk,
      closeInline,
    }),
    [
      open,
      checkingConfig,
      unconfiguredReason,
      openPolly,
      closePolly,
      showExchange,
      shownExchange,
      configured,
      askInline,
      inlineAsk,
      closeInline,
    ],
  );
  return <PollyContext.Provider value={value}>{children}</PollyContext.Provider>;
}
