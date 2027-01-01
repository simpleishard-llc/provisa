// Copyright (c) 2026 Kenneth Stott
// Canary: 36339437-81e1-47ba-8678-6d215196f04a
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2006: visits to the live demos are counted by the link that brought them and by whether a
// query was run (provisa/api/demo_visits.py). Nothing about who the visitor is is sent.

import { isDemoSandbox } from "../api/demoSandbox";
import { visitorActive } from "./browserStorage";

const API_BASE = import.meta.env.VITE_API_BASE || "";
export const FROM_PARAM = "from";
/** No link is known: a typed address, or a page of this deployment. */
const DIRECT = "direct";
/** The labels the server takes (demo_visits.CAME_FROM). Any other is a link mistyped by whoever
 * wrote it: the visit is counted by its site instead, and its demo still opens. */
const LABEL = /^[A-Za-z0-9._-]{1,64}$/;

/** The link this visit came from: its own label (`?from=hn`), else the host of the site that held
 * it. The waking page refreshing itself, and an ended sandbox offering its demo again, are this
 * deployment's own pages and name no link. */
export function cameFrom(
  search: URLSearchParams,
  referrer: string = document.referrer,
  ownHost: string = window.location.hostname,
): string {
  const label = search.get(FROM_PARAM);
  if (label !== null && LABEL.test(label)) return label;
  if (referrer === "") return DIRECT;
  const host = new URL(referrer).hostname;
  if (host === ownHost || isDemoSandbox(host.split(".")[0])) return DIRECT;
  return LABEL.test(host) ? host : DIRECT;
}

let said = false;

/** Say, once, that a query was run in this demo visit. Outside one it does nothing. A failure is
 * logged and leaves it to the next query: a count never stands in the way of the visitor's answer. */
export async function noteQueryRun(): Promise<void> {
  if (said || !visitorActive()) return;
  said = true;
  try {
    const res = await fetch(`${API_BASE}/sandboxes/queried`, { method: "POST" });
    if (!res.ok) throw new Error(`HTTP ${res.status}`);
  } catch (e: unknown) {
    said = false;
    console.error("the demo visit's query was not counted", e);
  }
}

/** Forget that it was said (for tests). */
export function forgetQueryRun(): void {
  said = false;
}
