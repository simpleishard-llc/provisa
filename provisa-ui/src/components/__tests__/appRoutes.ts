// Copyright (c) 2026 Kenneth Stott
// Canary: 6c1e0b7a-93f2-4d58-a1c4-2e7b9d0f4a63
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// The app's route table (App.tsx) as the REQ-2277 guards read it: every page route with the
// component that draws it, the file that component is lazily imported from, and the files a page
// draws. One reader, so the guards of rules 1, 3, 5 and 8 judge the same set of pages.

import { existsSync, readFileSync } from "node:fs";
import { dirname, resolve } from "node:path";

export const SRC = resolve(__dirname, "../..");
const APP = readFileSync(resolve(SRC, "App.tsx"), "utf8");

/** Elements a route's element wraps its page in, never the page itself. */
const WRAPPERS = /Gate$|^Suspense$|^NotAuthorized$|^PageLoading$/;
/** A route whose element only sends the reader on: it has no page of its own. */
const REDIRECTS = new Set(["Navigate", "HomeEntry", "AdminEntry"]);
/** Routes drawn outside the shell's pages: the demo opener, and the catch-all for signed-out use. */
const OUTSIDE_SHELL = new Set(['"*"', "{DEMO_ROUTE}"]);
/** Routes whose element is empty because their page is mounted once beside the routes, so it
 *  keeps its state (the Python worker and the notebook) while the reader is elsewhere. */
const MOUNTED_BESIDE: Record<string, string> = {
  "/python": "DataScienceHost",
  "/notebook": "DataScienceHost",
};

export interface PageRoute {
  path: string;
  component: string;
}

/** The first page component drawn in `seg`, past the gates and wrappers. */
function firstPage(seg: string): string {
  return [...seg.matchAll(/<([A-Z][A-Za-z]*)/g)]
    .map((m) => m[1])
    .filter((t) => t !== "Route" && !WRAPPERS.test(t))[0];
}

/** Every page route of App.tsx with the component that draws it. */
function readPageRoutes(): PageRoute[] {
  const out: PageRoute[] = [];
  // Routes written one by one.
  const starts = [...APP.matchAll(/path=/g)].map((m) => m.index);
  starts.forEach((start, i) => {
    const seg = APP.slice(start, starts[i + 1] ?? start + 3000);
    const raw = /^path=(\{[^}]*\}|"[^"]*")/.exec(seg)![1];
    if (OUTSIDE_SHELL.has(raw) || raw === "{path}") return;
    const page = firstPage(seg);
    if (!REDIRECTS.has(page)) out.push({ path: raw.slice(1, -1), component: page });
  });
  // The admin rights table: [path, right] pairs mapped onto one element.
  const table = /\{\(\s*\[([\s\S]*?)\]\s*as const\s*\)\.map\(\(\[path, capability\]\)/.exec(APP)!;
  const tablePage = firstPage(APP.slice(table.index + table[0].length));
  for (const m of table[1].matchAll(/\[\s*"(\/[^"]+)"\s*,/g)) {
    out.push({ path: m[1], component: tablePage });
  }
  // Paths mapped onto an empty element, their page mounted beside the routes.
  const list = /\{\[((?:\s*"\/[^"]+",?)+)\s*\]\.map\(\(path\)/.exec(APP)!;
  for (const m of list[1].matchAll(/"(\/[^"]+)"/g)) {
    out.push({ path: m[1], component: MOUNTED_BESIDE[m[1]] });
  }
  return out;
}

export const PAGE_ROUTES: readonly PageRoute[] = readPageRoutes();

/** The source file a component of App.tsx is lazily imported from. */
export function appComponentFile(component: string): string {
  const m = new RegExp(`const ${component} = lazyPage\\(\\(\\) =>\\s*import\\("([^"]+)"\\)`).exec(
    APP,
  );
  if (m === null) throw new Error(`App.tsx does not lazy-load ${component}`);
  return resolve(SRC, `${m[1]}.tsx`);
}

/** The files of the components `file` draws that it imports locally (one step). */
export function drawnChildren(file: string): string[] {
  const src = readFileSync(file, "utf8");
  const children: string[] = [];
  for (const m of src.matchAll(/import \{([^}]+)\} from "(\.[^"]+)"/g)) {
    const names = m[1].split(",").map((n) => n.trim().replace(/^type /, ""));
    if (!names.some((n) => new RegExp(`<${n}[\\s/>]`).test(src))) continue;
    for (const candidate of [`${m[2]}.tsx`, `${m[2]}/index.tsx`]) {
      const child = resolve(dirname(file), candidate);
      if (existsSync(child)) {
        children.push(child);
        break;
      }
    }
  }
  return children;
}

/** A file's source, and the files of the components it draws that it imports locally. */
export function drawnFiles(file: string): string[] {
  return [file, ...drawnChildren(file)];
}

/**
 * Every file a page draws, following drawn components through local imports, except into the
 * files `stopAt` holds (a work surface's component, judged on its own). Each file found maps to
 * the chain of files that drew it, the page first.
 */
export function drawnClosure(
  file: string,
  stopAt: ReadonlySet<string> = new Set(),
): Map<string, string[]> {
  const seen = new Map<string, string[]>([[file, [file]]]);
  const queue = [file];
  while (queue.length > 0) {
    const at = queue.shift()!;
    for (const child of drawnChildren(at)) {
      if (seen.has(child) || stopAt.has(child)) continue;
      seen.set(child, [...seen.get(at)!, child]);
      queue.push(child);
    }
  }
  return seen;
}
