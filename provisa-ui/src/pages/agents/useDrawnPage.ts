// Copyright (c) 2026 Kenneth Stott
// Canary: c56a252e-3ded-49b0-8a89-e3e7723253bd
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2465: the page an agent's layout fields would draw, asked of the server as they change.

import { useEffect, useState } from "react";
import {
  previewAgentPage,
  type AgentContract,
  type AgentDefinition,
  type AgentPageLayout,
} from "../../api/agents";
import { asSaved, lacksEssentials } from "./agentDraft";

export interface Drawn {
  of: AgentDefinition;
  page: AgentPageLayout;
  contract: AgentContract;
}

/** The page `agent` would draw, asked of the server as the form changes; the last good one stands,
 *  with why, while the agent as typed is refused. */
export function useDrawnPage(agent: AgentDefinition): {
  drawn: Drawn | null;
  refused: string | null;
  /** It lacks its name, domain or roles: no page is asked for until it has them. */
  waiting: boolean;
} {
  const [drawn, setDrawn] = useState<Drawn | null>(null);
  const [refused, setRefused] = useState<string | null>(null);
  const text = JSON.stringify(asSaved(agent));
  const waiting = lacksEssentials(agent);
  useEffect(() => {
    if (waiting) return;
    let live = true;
    const asked = setTimeout(() => {
      const of = JSON.parse(text) as AgentDefinition;
      previewAgentPage(of).then(
        (made) => {
          if (!live) return;
          setDrawn({ of, ...made });
          setRefused(null);
        },
        (e) => live && setRefused(e instanceof Error ? e.message : String(e)),
      );
    }, 300);
    return () => {
      live = false;
      clearTimeout(asked);
    };
  }, [text, waiting]);
  return { drawn, refused, waiting };
}
