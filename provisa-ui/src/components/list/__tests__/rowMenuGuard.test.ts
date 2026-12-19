// Copyright (c) 2026 Kenneth Stott
// Canary: f6562fef-f3a0-45dd-a9e7-f907a5aa2654
// Canary: placeholder
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2277 rule 13: a list row's actions are one overflow menu, the shared `RowMenu`, which carries
// the actions of the row's panel head. This guard reads every component's source (rowMenuRules.ts).
// The files below drew buttons in their rows, or their own actions cell, before the rule; the list
// only shrinks, so a new screen that bypasses `RowMenu` fails.

import { describe, it, expect } from "vitest";
import { readFileSync, readdirSync, statSync } from "node:fs";
import { join, relative, resolve } from "node:path";
import { checkRowMenuRules, type RowMenuRule } from "./rowMenuRules";

const SRC = resolve(__dirname, "../../..");

/** The files that draw a row's actions cell, or are the menu itself. */
const ROW_MENU_FILES = ["components/list/ListTable.tsx", "components/list/RowMenu.tsx"];

/** Screens whose rows still draw their own actions. Remove a file once it is converted. */
const NOT_YET_CONVERTED: readonly string[] = [
  "components/admin/AccessReviews.tsx",
  "components/admin/AiModelsTab.tsx",
  "components/admin/CacheManager.tsx",
  "components/admin/EmbeddedColumns.tsx",
  "components/admin/LocalUsersTab.tsx",
  "components/admin/MemberAccessForm.tsx",
  "components/admin/MergeRequestsPanel.tsx",
  "components/admin/RolesTab.tsx",
  "components/admin/SyntheticDatasetsPanel.tsx",
  "components/admin/syncing/EntrySync.tsx",
  "components/entitlements/EntitlementGrants.tsx",
  "pages/TablesPage.tsx",
  "pages/TeamPage.tsx",
  "pages/data-products/PromisesTable.tsx",
  "pages/tables/TableSuggestions.tsx",
];

function sourceFiles(dir: string): string[] {
  const out: string[] = [];
  for (const name of readdirSync(dir)) {
    const p = join(dir, name);
    if (statSync(p).isDirectory()) {
      if (name !== "__tests__" && name !== "node_modules" && name !== "i18n") {
        out.push(...sourceFiles(p));
      }
    } else if (/\.tsx$/.test(name) && !/\.test\.tsx$/.test(name)) {
      out.push(relative(SRC, p));
    }
  }
  return out;
}

const offenders = sourceFiles(SRC)
  .filter((file) => !ROW_MENU_FILES.includes(file))
  .filter((file) => checkRowMenuRules(readFileSync(join(SRC, file), "utf8")).length > 0)
  .sort();

describe("the row-menu rules fail what they are meant to fail", () => {
  const rules = (source: string): RowMenuRule[] => checkRowMenuRules(source).map((v) => v.rule);

  it("a screen drawing a row's actions cell itself", () => {
    expect(rules(`<ListActions><ActionIcon onClick={edit} /></ListActions>`)).toEqual([
      "inline-actions-cell",
    ]);
  });

  it("a button, icon button or menu inside a row", () => {
    expect(
      rules(`<ListRow><Table.Td><Button onClick={run}>Run</Button></Table.Td></ListRow>`),
    ).toEqual(["row-control"]);
    expect(
      rules(`<ListRow>\n<Table.Td>\n<ActionIcon onClick={x} />\n</Table.Td>\n</ListRow>`),
    ).toEqual(["row-control"]);
    expect(
      rules(`<ListRow><Table.Td><Menu><Menu.Target /><Menu.Item /></Menu></Table.Td></ListRow>`),
    ).toEqual(["row-control"]);
  });

  it("but not a row whose actions are its RowMenu, nor a button outside any row", () => {
    expect(
      rules(
        `<ListRow><Table.Td>{name}</Table.Td><RowMenu name={name} actions={actions} /></ListRow>`,
      ),
    ).toEqual([]);
    expect(rules(`<Group><Button onClick={add}>Add</Button></Group><ListRow />`)).toEqual([]);
    expect(rules(`<ListRow><Table.Td><ButtonLike /></Table.Td></ListRow>`)).toEqual([]);
  });
});

describe("REQ-2277 rule 13: every list row's actions are its RowMenu", () => {
  it("no screen outside the not-yet-converted list draws its own row actions", () => {
    const unlisted = offenders.filter((f) => !NOT_YET_CONVERTED.includes(f));
    expect(unlisted).toEqual([]);
  });

  it("the not-yet-converted list only shrinks: a converted screen leaves it", () => {
    const converted = NOT_YET_CONVERTED.filter((f) => !offenders.includes(f));
    expect(converted).toEqual([]);
  });
});
