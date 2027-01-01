// Copyright (c) 2026 Kenneth Stott
// Canary: 15d0d16c-4ae1-4f43-8924-734a6b9f34bd
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

/** Every word of the chat's own; an application passes those it says in another language. */
export interface AgentChatLabels {
  opening: string;
  signIn: string;
  signInAgain: string;
  tryAsking: string;
  placeholder: string;
  send: string;
  stop: string;
  startOver: string;
  working: string;
  you: string;
  attach: string;
  attachTooLarge: string;
  attachTooMany: string;
  detach: string;
  queued: string;
  sendNow: string;
  remove: string;
  yes: string;
  no: string;
  submit: string;
  somethingElse: string;
  typeAnswer: string;
  close: string;
  confirm: string;
  cancel: string;
  confirmed: string;
  cancelled: string;
  choiceClosed: string;
  choiceNone: string;
  makeChange: string;
  sendRequest: string;
  personChanged: string;
  updated: string;
  rows: string;
  download: string;
  graph: string;
  commandResult: string;
  planSteps: string;
  pending: string;
  running: string;
  done: string;
  failed: string;
  unfinished: string;
}

export const DEFAULT_LABELS: AgentChatLabels = {
  opening: "Opening…",
  signIn: "Waiting for you to sign in.",
  signInAgain: "Try again",
  tryAsking: "Try asking:",
  placeholder: "Ask a question…",
  send: "Send",
  stop: "Stop",
  startOver: "New conversation",
  working: "Working",
  you: "You",
  attach: "Attach a file",
  attachTooLarge: "A file may be at most 10 MB.",
  attachTooMany: "A conversation holds at most 5 files.",
  detach: "Remove the file",
  queued: "Waiting",
  sendNow: "Send now",
  remove: "Remove",
  yes: "Yes",
  no: "No",
  submit: "Submit",
  somethingElse: "Something else",
  typeAnswer: "Your answer",
  close: "Close",
  confirm: "Confirm",
  cancel: "Cancel",
  confirmed: "Confirmed.",
  cancelled: "Cancelled.",
  choiceClosed: "(closed without choosing)",
  choiceNone: "(none selected)",
  makeChange: "Make this change?",
  sendRequest: "Send this request?",
  personChanged: "Someone else is signed in now, so the conversation starts again.",
  updated: "Results updated:",
  rows: "rows",
  download: "Download",
  graph: "A graph",
  commandResult: "Command result",
  planSteps: "Steps",
  pending: "not started",
  running: "running",
  done: "done",
  failed: "failed",
  unfinished: "not finished",
};
