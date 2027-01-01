// Copyright (c) 2026 Kenneth Stott
// Canary: 3e8f1a52-9c6d-4b70-8a1f-5d2e7c9b0a34
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

import type { NavigateFunction } from "react-router-dom";
import {
  ANSWER_LIMIT,
  answered,
  askChoice,
  changeTitle,
  type ChoiceAnswer,
  type ClientToolResult,
  type ConfirmRequest,
  type PresentChoiceRequest,
} from "../../packages/agent-react/src/index";
import { readBack } from "./readBack";
import {
  mutationChanges,
  outcomeUnasked,
  refusalIn,
  requestChange,
  type Change,
  type RefusedChanges,
} from "./refusedChanges";
import { readScreen } from "./screenState";
import { parseUiActions, runUiActions } from "./uiActions";

/** REQ-2115: how long each of Polly's steps on a screen lets itself be seen, and how long a step
 * waits for its element while the screen mounts. */
const UI_STEP_PACE_MS = 700;
const UI_ELEMENT_WAIT_MS = 10_000;

/** How long a page may take to show what navigate handed it. A docs frame's first load and a
 * query on a loaded demo answer in seconds, and the OpenAPI page gives each a minute. */
const READ_BACK_WAIT_MS = 60_000;

/**
 * Client-executed MCP chat tools (REQ-1795) — the browser-only half of the tool set
 * provisa/api/mcp/chat.py declares. The server never runs these; when the model calls one, the
 * chat loop pauses (`awaiting_client_tools`) and the frontend (useMcpChat.ts) calls
 * `executeClientTool` here, then resumes the loop with the result.
 *
 * This module never imports the Apollo client directly (repo lint rule: only App.tsx may — every
 * other caller goes through a hook). `runMutation` is supplied by ChatPanel.tsx, which owns the
 * actual `useMutation` calls, so every mutation dispatched here rides the user's own Apollo
 * session — the SAME authorization (capability checks, domain gates, RLS, the REQ-434
 * creation-request queue for under-privileged callers) a manual click would hit applies
 * unchanged, no new privilege surface. `confirm` similarly defers the actual dialog to ChatPanel.
 */

export type {
  ChoiceAnswer,
  ChoiceMode,
  ClientToolResult,
  ConfirmRequest,
  PresentChoiceRequest,
} from "../../packages/agent-react/src/index";

export interface ClientToolContext {
  navigate: NavigateFunction;
  confirm: (opts: ConfirmRequest) => Promise<boolean>;
  runMutation: (name: string, variables: Record<string, unknown>) => Promise<ClientToolResult>;
  // REQ-2114: any admin mutation, sent by the user's own Apollo session; and a file the user
  // chooses for a route that uploads one (null when they cancel).
  runAdminMutation: (mutation: string, variables: Record<string, unknown>) => Promise<AdminAnswer>;
  /** REQ-2114: the changes the server refused since the person's last question. */
  refusals: RefusedChanges;
  /** The sentence a corrected change is confirmed with, saying why the last one was refused. */
  refusedBefore: (reason: string) => string;
  chooseFile: (prompt: string) => Promise<File | null>;
  // A change admin_request sent to `path`, whatever its outcome: the screens showing what it may
  // have changed read again, as after a person's edit (pollyWrites.ts).
  changed: (path: string) => void;
  // REQ-1810: renders a multiple-choice / checklist / yes-no widget and resolves with the user's
  // answer — the same pause-the-loop-and-wait pattern `confirm` already uses for refresh_mv.
  presentChoice: (req: PresentChoiceRequest) => Promise<ChoiceAnswer>;
}

/** What a mutation sent as the user answered. `data`: its answer, each mutation's under its name. */
export interface AdminAnswer extends ClientToolResult {
  data?: Record<string, unknown> | null;
}

/** What a change proposed again as it was refused answers: it is not put to the person. */
const notAskedAgain = (reason: string): ClientToolResult => ({
  success: false,
  message:
    `Not put to the user again: this same change was refused. ${reason} Correct what the reason ` +
    "names and propose the corrected change, or say what was refused and why.",
});

const CHANGE_TITLES = { makeChange: "Make this change?", sendRequest: "Send this request?" };

export const CLIENT_TOOL_NAMES = new Set([
  "navigate",
  "refresh_mv",
  "present_choice",
  "admin_mutation",
  "admin_request",
  "read_screen",
]);

/** REQ-2114: one of the UI's admin REST routes, called from the user's session -- the global
 * fetch interceptor attaches their sign-in and acting roles, as for any page's call. */
async function adminRequest(
  input: Record<string, unknown>,
  ctx: ClientToolContext,
): Promise<ClientToolResult> {
  const method = String(input.method ?? "GET").toUpperCase();
  const path = String(input.path ?? "");
  // The app's own routes only: a path from the root, never another origin ("//host/...").
  if (!path.startsWith("/") || path.startsWith("//"))
    return { success: false, message: "admin_request: 'path' must start with /" };
  if (method === "GET") return send(path, { method });
  // A file is chosen as it is sent, so an upload is never the same request.
  const asked = requestChange(method, path, input.upload === true ? {} : pick(input));
  const change = await prepareChange(method, path, input, asked, ctx);
  if ("cancelled" in change) return { success: false, message: change.cancelled };
  if ("repeated" in change) return notAskedAgain(change.repeated);
  try {
    const { refusal, ...result } = await sendChange(change.path, change.init);
    if (refusal === undefined) return result; // not known to be refused or made
    ctx.refusals.answered([asked], [refusal]);
    return refusal === null ? result : { ...result, success: false, refused: refusal };
  } finally {
    // Sent, whatever its outcome: what it may have changed is read again, as after a person's edit.
    ctx.changed(change.path);
  }
}

/** What of `input` a request to a route sends. */
const pick = ({ body, archive }: Record<string, unknown>) => ({ body, archive });

/** Send a change, and say why it was refused: null when it was made, none when the server failed
 *  before it could say. */
async function sendChange(
  path: string,
  init: RequestInit,
): Promise<ClientToolResult & { refusal?: string | null }> {
  const res = await fetch(path, init);
  const said = await res.clone().text();
  const result = await answered(path, res);
  if (res.status >= 500) return result;
  const json = (res.headers.get("content-type") ?? "").includes("json") && said !== "";
  const body: unknown = json ? JSON.parse(said) : said;
  if (res.ok) return { ...result, refusal: refusalIn(body) };
  // A route states its reason as `detail`; one that states it otherwise is told as it answered.
  const detail = body !== null && typeof body === "object" && "detail" in body && body.detail;
  const reason = typeof detail === "string" ? detail : said;
  return { ...result, refusal: (reason || result.message).slice(0, ANSWER_LIMIT) };
}

/** That a change like `changes` was refused and why, for the dialog of the one correcting it. */
function correction(changes: Change[], ctx: ClientToolContext): Pick<ConfirmRequest, "refused"> {
  const reason = ctx.refusals.correcting(changes);
  return reason === undefined ? {} : { refused: ctx.refusedBefore(reason) };
}

/** What a mutation sent as the user came to. A refusal is one whether it is an error of the API or
 *  an answer whose success is false. */
function madeOrRefused(
  changes: Change[],
  { data, ...result }: AdminAnswer,
  ctx: ClientToolContext,
): ClientToolResult {
  if (result.refused !== undefined) {
    ctx.refusals.answered(
      changes,
      changes.map(() => result.refused!),
    );
    return result;
  }
  if (!result.success) return result; // it did not reach the server, or got no answer
  const answers = changes.map(({ answeredAs }) => data?.[answeredAs]);
  if (answers.some(outcomeUnasked)) {
    return {
      success: false,
      message:
        "The mutation did not select success, message and code, so whether the change was made " +
        "is not known. Read what is there now before proposing anything.",
    };
  }
  const refusals = answers.map(refusalIn);
  ctx.refusals.answered(changes, refusals);
  const reasons = refusals.filter((reason) => reason !== null);
  if (reasons.length === 0) return result;
  const refused = reasons.join(" ");
  return { success: false, message: `Refused: ${refused}\n${result.message}`, refused };
}

/** A change admin_request sends, once the user confirmed it and chose any file it uploads. */
async function prepareChange(
  method: string,
  path: string,
  input: Record<string, unknown>,
  asked: Change,
  ctx: ClientToolContext,
): Promise<{ path: string; init: RequestInit } | { cancelled: string } | { repeated: string }> {
  const repeated = input.upload === true ? null : ctx.refusals.repeated([asked]);
  if (repeated !== null) return { repeated };
  const summary = String(input.summary ?? "");
  const body =
    input.body && typeof input.body === "object"
      ? (input.body as Record<string, unknown>)
      : undefined;
  // REQ-1984: code Polly wrote (upload_code), handed as its files, for the user to read before
  // confirming, and their zip archive (base64), which is the body.
  const archive = typeof input.archive === "string" ? input.archive : null;
  const files =
    input.files && typeof input.files === "object"
      ? Object.entries(input.files as Record<string, unknown>).map(
          ([name, text]) => `--- ${name} ---\n${String(text)}`,
        )
      : [];
  const ok = await ctx.confirm({
    title: changeTitle(path, CHANGE_TITLES),
    message: summary,
    ...correction([asked], ctx),
    detail: [`${method} ${path}`, body ? JSON.stringify(body, null, 2) : "", ...files]
      .filter(Boolean)
      .join("\n"),
  });
  if (!ok) return { cancelled: "Cancelled by the user." };
  if (archive !== null) {
    const bytes = Uint8Array.from(atob(archive), (c) => c.charCodeAt(0));
    return { path, init: { method, headers: { "Content-Type": "application/zip" }, body: bytes } };
  }
  if (input.upload === true) {
    // The app's upload routes take the file's own bytes as the body, as the UI's uploads send
    // them; a route that names the file takes it in the path, where {filename} stands for it.
    const file = await ctx.chooseFile(summary);
    if (!file) return { cancelled: "Cancelled by the user: no file was chosen." };
    // Typed as the file is, as a page's own upload sends it (an image route reads its kind
    // from Content-Type); a file the browser cannot type goes as plain bytes.
    return {
      path: path.replaceAll("{filename}", encodeURIComponent(file.name)),
      init: {
        method,
        headers: { "Content-Type": file.type || "application/octet-stream" },
        body: file,
      },
    };
  }
  if (body) {
    return {
      path,
      init: { method, headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) },
    };
  }
  return { path, init: { method } };
}

async function send(path: string, init: RequestInit): Promise<ClientToolResult> {
  return answered(path, await fetch(path, init));
}

export async function executeClientTool(
  name: string,
  input: Record<string, unknown>,
  ctx: ClientToolContext,
): Promise<ClientToolResult> {
  if (name === "navigate") {
    const route = String(input.route ?? "");
    if (!route) return { success: false, message: "navigate: 'route' is required" };
    // REQ-1846: an optional react-router location.state payload — the SAME mechanism in-app
    // hyperlinks already use to deep-link a prepared value into a destination page (e.g.
    // QueryPage.tsx's AutoRunFromNav reads location.state.query/autoRun to populate and run a
    // GraphQL query the instant the page mounts). Generic passthrough, not hardcoded to one
    // page, so any route that already reads its own location.state keys keeps working here too.
    const state =
      input.state && typeof input.state === "object"
        ? (input.state as Record<string, unknown>)
        : undefined;
    // REQ-2115: steps on the screen the route opens, each shown as it is taken.
    const actions = input.actions === undefined ? [] : parseUiActions(input.actions);
    if (typeof actions === "string") return { success: false, message: `navigate: ${actions}` };
    ctx.navigate(route, state ? { state } : undefined);
    // Handed state is on the page only when the screen shows it: never "Navigated" on faith. A
    // link's query is state too, on a page that keeps its state in its URL.
    const asked = state ?? (route.includes("?") ? {} : null);
    const opened = asked ? await readBack(route, asked, READ_BACK_WAIT_MS) : null;
    const seen = opened?.screen ? `\nThe screen: ${JSON.stringify(opened.screen)}` : "";
    if (opened && !opened.shown) {
      const refused = `navigate: ${route} did not take what it was handed: ${opened.difference}.`;
      return { success: false, message: `${refused}${seen}`.slice(0, ANSWER_LIMIT) };
    }
    if (actions.length === 0) {
      return { success: true, message: `Navigated to ${route}${seen}`.slice(0, ANSWER_LIMIT) };
    }
    const { success, steps } = await runUiActions(actions, {
      confirm: async (question) => (await ctx.presentChoice({ question, mode: "yes_no" })) === true,
      paceMs: UI_STEP_PACE_MS,
      waitMs: UI_ELEMENT_WAIT_MS,
    });
    return { success, message: [`Navigated to ${route}.${seen}`, ...steps].join("\n") };
  }

  if (name === "refresh_mv") {
    const mvId = String(input.mv_id ?? "");
    if (!mvId) return { success: false, message: "refresh_mv: 'mv_id' is required" };
    const ok = await ctx.confirm({
      title: "Refresh materialized view?",
      message: `Refresh "${mvId}" now?`,
    });
    if (!ok) return { success: false, message: "Cancelled by the user." };
    return ctx.runMutation("refresh_mv", { mvId });
  }

  if (name === "admin_mutation") {
    const mutation = String(input.mutation ?? "");
    const summary = String(input.summary ?? "");
    if (!mutation) return { success: false, message: "admin_mutation: 'mutation' is required" };
    const variables =
      input.variables && typeof input.variables === "object"
        ? (input.variables as Record<string, unknown>)
        : {};
    const changes = mutationChanges(mutation, variables);
    const repeated = ctx.refusals.repeated(changes);
    if (repeated !== null) return notAskedAgain(repeated);
    const ok = await ctx.confirm({
      title: "Make this change?",
      message: summary,
      ...correction(changes, ctx),
      detail: Object.keys(variables).length
        ? `${mutation}\n\n${JSON.stringify(variables, null, 2)}`
        : mutation,
    });
    if (!ok) return { success: false, message: "Cancelled by the user." };
    return madeOrRefused(changes, await ctx.runAdminMutation(mutation, variables), ctx);
  }

  if (name === "admin_request") return adminRequest(input, ctx);

  // REQ-2115: what the user is looking at, read from their own session.
  if (name === "read_screen") {
    const screen = await readScreen(UI_ELEMENT_WAIT_MS);
    if (typeof screen === "string") return { success: false, message: `read_screen: ${screen}` };
    return { success: true, message: JSON.stringify(screen).slice(0, ANSWER_LIMIT) };
  }

  if (name === "present_choice") return askChoice(input, ctx.presentChoice);

  throw new Error(`unknown client tool ${JSON.stringify(name)}`);
}
