// Copyright (c) 2026 Kenneth Stott
// Canary: 9356fd27-7dad-4c6a-89b3-a9008f800fbe
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2368: the flow preset lays out in a Web Worker (elkWorker); jsdom has none, so a test that
// runs the preset stubs the page's Worker with this one (vi.stubGlobal("Worker", PageWorker)).

import { createRequire } from "node:module";

/** elkjs's worker script as Node loads it: the same dispatcher, answering in this thread. */
interface ScriptWorker {
  postMessage(message: unknown): void;
  onmessage: ((event: { data: unknown }) => void) | null;
}
const { Worker: ElkScript } = createRequire(import.meta.url)("elkjs/lib/elk-worker.min.js") as {
  Worker: new (url: string) => ScriptWorker;
};

/** The page's Web Worker, as jsdom has none: it records what it is made with and sent, and runs
 * elkjs's worker script on what it is sent. */
export class PageWorker {
  static made: PageWorker[] = [];
  onmessage: ((event: { data: unknown }) => void) | null = null;
  readonly sent: string[] = [];
  terminated = false;
  private readonly script: ScriptWorker;
  readonly url: string;
  constructor(url: string) {
    this.url = url;
    PageWorker.made.push(this);
    this.script = new ElkScript(url);
    this.script.onmessage = (event) => this.onmessage?.(event);
  }
  postMessage(message: { cmd: string }) {
    this.sent.push(message.cmd);
    this.script.postMessage(message);
  }
  terminate() {
    this.terminated = true;
  }
}
