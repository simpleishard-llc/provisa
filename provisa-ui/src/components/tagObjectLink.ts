// Copyright (c) 2026 Kenneth Stott
// Canary: 9b1e6d34-0c7a-4f52-8a3d-2e5f7c1b8d46
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// A tagged object named by its canonical key ("table:7", "section:3:heading:Scope"): the panel it
// opens, built by detailHref (entityHref for a column and a section), and what to call it.

import { entityHref, sectionMark } from "../lib/entityHref";
import { detailHref } from "./list/useDetailParam";

type Panel = Parameters<typeof detailHref>[0];

const PANELS: Record<string, Panel> = {
  source: "sources",
  domain: "domains",
  table: "tables",
  relationship: "relationships",
  command: "commands",
  product: "products",
  term: "ontology",
  rls_rule: "rls",
  role: "roles",
  metric: "metrics",
  document: "library",
};

/** A tagged object's key after its kind, split at its first ``:``: a column's table id and the
 *  column (``column:7:amount``), a command column's command and column, a section's document and
 *  its mark (``section:3:heading:Scope``). A column name or heading may itself hold a ``:``. */
function parts(objectKey: string): [string, string] {
  const rest = objectKey.slice(objectKey.indexOf(":") + 1);
  const at = rest.indexOf(":");
  return [rest.slice(0, at), rest.slice(at + 1)];
}

/** A section's heading or page, from its key's mark (``heading:Scope``, ``page:3``). */
export function sectionOf(objectKey: string): { heading: string | null; page: number | null } {
  const [, mark] = parts(objectKey);
  const [how, value] = [mark.slice(0, mark.indexOf(":")), mark.slice(mark.indexOf(":") + 1)];
  return how === "heading"
    ? { heading: value, page: null }
    : { heading: null, page: Number(value) };
}

/** The link to the panel of the object a tag assignment is on, by the assignment's object type
 *  and key. A column opens its table's Columns section with the column marked and in view, a
 *  section its document's Sections tab at the section, a command's output column its command's
 *  Columns section with the column marked and in view (REQ-1159). */
export function objectHref(objectType: string, objectKey: string): string {
  if (objectType === "column") {
    const [table, column] = parts(objectKey);
    return entityHref("column", column, Number(table));
  }
  if (objectType === "section") {
    const [document] = parts(objectKey);
    const { heading, page } = sectionOf(objectKey);
    return entityHref("section", document, undefined, sectionMark(heading, page));
  }
  if (objectType === "command_column") {
    const [command, column] = parts(objectKey);
    return detailHref("commands", command, "columns", { column });
  }
  return detailHref(PANELS[objectType], objectKey.slice(objectKey.indexOf(":") + 1));
}
