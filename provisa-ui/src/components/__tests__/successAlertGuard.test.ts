// Copyright (c) 2026 Kenneth Stott
// Canary: bb16e467-3670-4fc3-84ee-9269a427c2af
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2386: a success confirmation (Saved, Deleted, Sent, Copied and the like) is a green toast
// through notifySuccess (lib/notifySuccess.ts), never an inline green Alert. This guard reads every
// component's TSX for an <Alert> whose color can be green. The files below draw one on purpose: a
// standing status or a result the reader must read or act on in place, not a confirmation.

import { describe, it, expect } from "vitest";
import { readFileSync, readdirSync, statSync } from "node:fs";
import { join, relative, resolve } from "node:path";

const SRC = resolve(__dirname, "../..");

/** The green Alerts that are standing status or a result to act on, and why: each file's count. */
const STANDING: Readonly<Record<string, [number, string]>> = {
  "pages/QueryPage.tsx": [1, "a redirected result holds the link the reader opens to fetch it"],
  "pages/tables/DataQualityPanel.tsx": [1, "a dry run's result holds its per-check table"],
  "pages/sources/Microsoft365Fields.tsx": [
    2,
    "the mailboxes a check found, and the account the source stays connected as",
  ],
  "pages/sources/GoogleWorkspaceFields.tsx": [
    2,
    "the mailboxes a check found, and the account the source stays connected as",
  ],
  "pages/sources/SourceDetailPanel.tsx": [
    1,
    "a profiler run lists each table's outcome, read or failed, to be read in place",
  ],
  "pages/tables/TableSectionsRead.tsx": [
    1,
    "a table's refresh policy, shown while the table is open (teal for scheduled)",
  ],
  "components/admin/RepoIntegrationPanel.tsx": [
    1,
    "whether the repository remote exists; its missing twin offers the create action in place",
  ],
  "components/admin/BillingTab.tsx": [
    1,
    "a plan change states the minimums charged and where the engine moved, to be read in place",
  ],
};

/** Every opening <Alert ...> tag in a source, braces balanced so a JSX icon prop stays inside. */
function alertTags(source: string): string[] {
  const tags: string[] = [];
  let at = source.indexOf("<Alert");
  while (at !== -1) {
    const next = source[at + "<Alert".length];
    if (next === undefined || /[\s>/]/.test(next)) {
      let depth = 0;
      let end = at + 1;
      for (; end < source.length; end++) {
        const c = source[end];
        if (c === "{") depth++;
        else if (c === "}") depth--;
        else if (c === ">" && depth === 0) break;
      }
      tags.push(source.slice(at, end + 1));
    }
    at = source.indexOf("<Alert", at + 1);
  }
  return tags;
}

/** The tags among those whose color prop can resolve to green (or teal). */
function greenAlerts(source: string): string[] {
  return alertTags(source).filter((tag) => {
    const color = /\bcolor=(\{(?:[^{}]|\{[^{}]*\})*\}|"[^"]*")/.exec(tag);
    return color !== null && /["'](green|teal)["']|^"(green|teal)"$/.test(color[1]);
  });
}

function componentFiles(dir: string): string[] {
  const out: string[] = [];
  for (const name of readdirSync(dir)) {
    const p = join(dir, name);
    if (statSync(p).isDirectory()) {
      if (name !== "__tests__" && name !== "node_modules") out.push(...componentFiles(p));
    } else if (name.endsWith(".tsx") && !name.includes(".test.")) {
      out.push(relative(SRC, p));
    }
  }
  return out;
}

describe("the success-alert guard fails what it is meant to fail", () => {
  it("finds a literal green Alert and a ternary that can be green", () => {
    expect(greenAlerts(`<Alert color="green">Saved.</Alert>`)).toHaveLength(1);
    expect(greenAlerts(`<Alert color={ok ? "green" : "red"} mb="xs">x</Alert>`)).toHaveLength(1);
    expect(greenAlerts(`<Alert color="green" icon={<Check size={16} />}>x</Alert>`)).toHaveLength(
      1,
    );
  });

  it("passes a red, yellow or blue Alert and a green notification", () => {
    expect(greenAlerts(`<Alert color="red">x</Alert>`)).toEqual([]);
    expect(greenAlerts(`<Alert color={note ? "yellow" : "blue"}>x</Alert>`)).toEqual([]);
    expect(greenAlerts(`notifications.show({ color: "green", message })`)).toEqual([]);
    expect(greenAlerts(`<AlertTriangle color="green" />`)).toEqual([]);
  });
});

describe("no inline green Alert confirms a success (REQ-2386)", () => {
  const counts = Object.fromEntries(
    componentFiles(SRC)
      .map((file) => [file, greenAlerts(readFileSync(join(SRC, file), "utf8")).length] as const)
      .filter(([, n]) => n > 0),
  );

  it("only the standing-status files draw a green Alert, each no more than listed", () => {
    const expected = Object.fromEntries(Object.entries(STANDING).map(([f, [n]]) => [f, n]));
    expect(counts).toEqual(expected);
  });
});
