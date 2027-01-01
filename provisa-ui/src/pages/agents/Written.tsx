// Copyright (c) 2026 Kenneth Stott
// Canary: 0009db0b-bac8-4ed7-968f-446d08699b0d
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2465: a text of an agent, its own or its owners', as Markdown.

import ReactMarkdown from "react-markdown";
import remarkGfm from "remark-gfm";
import { MarkdownLink } from "../../components/DocsLink";

const MARKDOWN = { a: MarkdownLink };

export function Written({ text }: { text: string }) {
  return (
    <div className="agent-text">
      <ReactMarkdown remarkPlugins={[remarkGfm]} components={MARKDOWN}>
        {text}
      </ReactMarkdown>
    </div>
  );
}
