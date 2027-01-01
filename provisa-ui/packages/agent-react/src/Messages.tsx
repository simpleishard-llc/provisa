// Copyright (c) 2026 Kenneth Stott
// Canary: f14afa3f-a58d-4689-9ef1-c2c55b822f5e
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// A message of the chat: its plan, its words, what it handed over and the results it made.

import { useState, type ComponentPropsWithoutRef } from "react";
import ReactMarkdown from "react-markdown";
import remarkGfm from "remark-gfm";
import type { AgentImage, AgentResultValue, ChatArtifact, ResultsVersion } from "./format.js";
import type { AgentChatLabels } from "./labels.js";
import { TemplateView } from "./TemplateView.js";
import type { ChatMsg, ChatPlan } from "./useConversation.js";

type SaveFile = (link: string) => Promise<void>;

/** The most rows of a result drawn; its count says how many there are. */
const ROWS_DRAWN = 50;

/** A link out opens beside the application. One to a page of Provisa's own is its words alone: the
 *  application is not there. */
function Link({ href, children }: ComponentPropsWithoutRef<"a">) {
  if (href === undefined || !/^https?:\/\//i.test(href)) return <>{children}</>;
  return (
    <a href={href} target="_blank" rel="noopener noreferrer">
      {children}
    </a>
  );
}

/** Text as markdown. A picture is its words: drawing it would ask an address the model wrote. */
export function Written({ text }: { text: string }) {
  return (
    <ReactMarkdown
      remarkPlugins={[remarkGfm]}
      components={{ a: ({ node: _, ...link }) => <Link {...link} />, img: ({ alt }) => <>{alt}</> }}
    >
      {text}
    </ReactMarkdown>
  );
}

const MARKS = { pending: "○", running: "◌", done: "✓", failed: "✗", unfinished: "–" } as const;

function Plan({ plan, labels }: { plan: ChatPlan; labels: AgentChatLabels }) {
  return (
    <ol className="provisa-chat-plan" aria-label={labels.planSteps}>
      {plan.steps.map((step, i) => {
        // A step still running when the answer ended was stopped, or broke off.
        const status = step.status === "running" && !plan.live ? "unfinished" : step.status;
        return (
          <li key={i} data-status={status}>
            <span role="img" aria-label={labels[status]}>
              {MARKS[status]}
            </span>{" "}
            {step.text}
            {step.result !== undefined && <small> {step.result}</small>}
          </li>
        );
      })}
    </ol>
  );
}

/** A result too large to show, saved when it is asked for. */
function SavedFile({
  file,
  labels,
  onSave,
}: {
  file: Extract<ChatArtifact, { kind: "file" }>;
  labels: AgentChatLabels;
  onSave: SaveFile;
}) {
  const [saving, setSaving] = useState(false);
  const [failed, setFailed] = useState<string | null>(null);
  const save = async () => {
    setSaving(true);
    setFailed(null);
    try {
      await onSave(file.redirect_url);
    } catch (e) {
      setFailed(e instanceof Error ? e.message : String(e));
    } finally {
      setSaving(false);
    }
  };
  return (
    <p>
      <button type="button" disabled={saving} onClick={() => void save()}>
        {labels.download}: {file.row_count} {labels.rows}
      </button>
      {failed !== null && <span role="alert"> {failed}</span>}
    </p>
  );
}

/** REQ-2478: an image a command or an agent returned, over its caption. */
function Picture({ image }: { image: AgentImage }) {
  return (
    <figure>
      <img src={`data:${image.media_type};base64,${image.content}`} alt={image.caption} />
      {image.caption !== "" && <figcaption>{image.caption}</figcaption>}
    </figure>
  );
}

function Artifact({
  artifact,
  labels,
  onSave,
}: {
  artifact: ChatArtifact;
  labels: AgentChatLabels;
  onSave: SaveFile;
}) {
  switch (artifact.kind) {
    case "graph": {
      const src = `data:image/png;base64,${artifact.png}`;
      return (
        <figure>
          <img src={src} alt={labels.graph} />
          <figcaption>
            <a href={src} download="graph.png">
              {labels.download}
            </a>
          </figcaption>
        </figure>
      );
    }
    case "download":
      return (
        <p>
          <a
            href={`data:${artifact.content_type};base64,${artifact.data}`}
            download={artifact.filename}
          >
            {labels.download}: {artifact.filename}
          </a>
        </p>
      );
    case "file":
      return <SavedFile file={artifact} labels={labels} onSave={onSave} />;
    case "image":
      return <Picture image={artifact} />;
    case "template":
      return (
        <TemplateView
          artifact={artifact}
          title={`${labels.commandResult}: ${artifact.name}`}
          // The application's page says its language; the chat has none of its own.
          locale={document.documentElement.lang}
          className="provisa-chat-template"
        />
      );
  }
}

const cell = (value: unknown): string =>
  value === null || value === undefined
    ? ""
    : typeof value === "object"
      ? JSON.stringify(value)
      : String(value);

function Table({ columns, rows }: { columns: string[]; rows: Record<string, unknown>[] }) {
  return (
    <div className="provisa-chat-table">
      <table>
        <thead>
          <tr>
            {columns.map((c) => (
              <th key={c} scope="col">
                {c}
              </th>
            ))}
          </tr>
        </thead>
        <tbody>
          {rows.map((row, i) => (
            <tr key={i}>
              {columns.map((c) => (
                <td key={c}>{cell(row[c])}</td>
              ))}
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

function Result({ result, labels }: { result: AgentResultValue; labels: AgentChatLabels }) {
  if (result.type === "text") return <Written text={result.value} />;
  if (result.type === "image") return <Picture image={result.value} />;
  if (result.type === "estimates") {
    return (
      <dl>
        {result.value.map((e) => (
          <div key={e.name}>
            <dt>{e.name.replaceAll("_", " ")}</dt>
            <dd>
              {e.value} {e.unit}
              {e.low !== null && e.high !== null && (
                <small>
                  {" "}
                  ({e.low} – {e.high})
                </small>
              )}
              {e.basis !== null && <small> {e.basis}</small>}
            </dd>
          </div>
        ))}
      </dl>
    );
  }
  const drawn = result.value.slice(0, ROWS_DRAWN);
  const total = result.made_by?.total_rows ?? result.value.length;
  return (
    <>
      <Table columns={result.columns} rows={drawn} />
      {total > drawn.length && (
        <small>
          {drawn.length} / {total} {labels.rows}
        </small>
      )}
    </>
  );
}

function Results({ version, labels }: { version: ResultsVersion; labels: AgentChatLabels }) {
  return (
    <div className="provisa-chat-results">
      <p>
        {labels.updated} {version.changed}
      </p>
      {Object.entries(version.results).map(([name, result]) => (
        <Result key={name} result={result} labels={labels} />
      ))}
    </div>
  );
}

export function AgentMessage({
  message,
  author,
  live,
  labels,
  onSave,
}: {
  message: ChatMsg;
  author: string;
  /** It is being answered now. */
  live: boolean;
  labels: AgentChatLabels;
  onSave: SaveFile;
}) {
  const { text, artifacts, plan, version, role } = message;
  return (
    <article className="provisa-chat-message" data-role={role} aria-label={author}>
      {plan !== undefined && <Plan plan={plan} labels={labels} />}
      {text !== "" ? (
        <Written text={text} />
      ) : (
        live &&
        role === "assistant" && (
          <p role="status" className="provisa-chat-working">
            {labels.working}…
          </p>
        )
      )}
      {artifacts?.map((artifact, i) => (
        <Artifact key={i} artifact={artifact} labels={labels} onSave={onSave} />
      ))}
      {version !== undefined && <Results version={version} labels={labels} />}
    </article>
  );
}
