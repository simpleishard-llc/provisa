// Copyright (c) 2026 Kenneth Stott
// Canary: 8b2d6f17-4c93-4e0a-a5d1-7f3e9c2b6a48
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2436: whether inline Polly is offered, and the statement an answer offers to write.

import { usePolly } from "../context/pollyState";
import { useCapability } from "../hooks/useCapability";

/** Whether inline Polly is offered: the person holds the chat right and her model is configured
 *  (REQ-1804). */
export function useInlinePollyReady(): boolean {
  const { configured } = usePolly();
  const chat = useCapability("chat");
  return chat && configured === true;
}

/** The last fenced code block of `text`, or null when it has none. */
export function lastCodeBlock(text: string): string | null {
  const blocks = [...text.matchAll(/```[^\n`]*\n([\s\S]*?)```/g)];
  if (blocks.length === 0) return null;
  return blocks[blocks.length - 1][1].replace(/\n$/, "");
}
