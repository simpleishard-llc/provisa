// Copyright (c) 2026 Kenneth Stott
// Canary: d3a82c31-1dc8-4bc5-8907-1ff0b2ae245b
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2277 (maintainer 2026-12-19): every create button reads "+ <Thing>", the plus icon then the
// bare noun, drawn by the shared CreateButton. A page head's create action (a PageCommand whose
// description is a pageCommands.add* string, or the Team page's pageCommands.invite) holds a
// CreateButton; so do the admin pages' create
// buttons inside their tabs and panels (IN_PANEL). A CreateButton's label is the bare noun: it
// never starts with "+", "Add", "New" or "Create", and no button anywhere reads "New <thing>".
// No button on any page or panel puts a verb next to its plus (maintainer 2026-12-20: "+ Add
// offer" reads "+ Offer"): a plain Button drawing a plus icon never reads "Add", "New" or
// "Create" <thing>.

import { describe, it, expect } from "vitest";
import { readFileSync, readdirSync, statSync } from "node:fs";
import { join, relative, resolve } from "node:path";

const SRC = resolve(__dirname, "../..");
const EN = join(SRC, "i18n/locales/en");

/** Files whose page head create action is not drawn by CreateButton yet. Shrink only: a file
 * leaves the list when it is converted, and the guard fails while a converted file stays on it. */
const NOT_YET_CONVERTED: ReadonlySet<string> = new Set<string>();

/** A page head create action's description key. */
const CREATE_COMMAND = /pageCommands\.(?:add\w*|invite)\b/;

/** Admin create buttons inside a tab or a panel: the file and the button's data-testid. */
const IN_PANEL: ReadonlyArray<[string, string]> = [
  ["components/admin/AiModelsTab.tsx", "ai-models-add-vector"],
  ["components/admin/AiModelsTab.tsx", "ai-models-add-endpoint"],
  ["components/admin/GrantEditor.tsx", "org-regions-add-region"],
  ["components/admin/GrantEditor.tsx", "org-regions-add-store"],
];

function sources(dir: string, out: string[] = []): string[] {
  for (const name of readdirSync(dir)) {
    const path = join(dir, name);
    if (statSync(path).isDirectory()) {
      if (name !== "__tests__" && name !== "i18n") sources(path, out);
    } else if (name.endsWith(".tsx")) out.push(path);
  }
  return out;
}

/** The English catalog, flattened: "ns.key" → string. */
function english(): Map<string, string> {
  const out = new Map<string, string>();
  const walk = (node: unknown, path: string) => {
    if (node && typeof node === "object")
      for (const [k, v] of Object.entries(node)) walk(v, path ? `${path}.${k}` : k);
    else out.set(path, String(node));
  };
  for (const f of readdirSync(EN))
    if (f.endsWith(".json")) walk(JSON.parse(readFileSync(join(EN, f), "utf8")), "");
  walk(JSON.parse(readFileSync(join(SRC, "i18n/locales/en.json"), "utf8")), "");
  return out;
}

/** The end of the JSX opening tag starting at `start` (braces balanced), or -1. */
function tagEnd(source: string, start: number): number {
  let depth = 0;
  for (let i = start; i < source.length; i++) {
    const c = source[i];
    if (c === "{") depth++;
    else if (c === "}") depth--;
    else if (c === ">" && depth === 0 && source[i - 1] !== "=") return i;
  }
  return -1;
}

/** Each page head create action: the PageCommand's opening tag and its body. */
function createCommands(source: string): { tag: string; body: string }[] {
  const out: { tag: string; body: string }[] = [];
  let at = source.indexOf("<PageCommand");
  while (at >= 0) {
    const end = tagEnd(source, at);
    const tag = source.slice(at, end + 1);
    if (/^<PageCommand\b/.test(tag) && new RegExp(`"${CREATE_COMMAND.source}"`).test(tag)) {
      const close = source.indexOf("</PageCommand>", end);
      out.push({ tag, body: source.slice(end + 1, close) });
    }
    at = source.indexOf("<PageCommand", at + 1);
  }
  return out;
}

/** The translation keys a CreateButton's label reads. */
function createButtonLabels(source: string): string[] {
  const out: string[] = [];
  for (const m of source.matchAll(/<CreateButton\b/g)) {
    const tag = source.slice(m.index, tagEnd(source, m.index) + 1);
    const label = tag.match(/\blabel=\{\s*(?:t|translate)\(\s*"([^"]+)"/);
    if (label) out.push(label[1]);
  }
  return out;
}

/** The literal labels CreateButtons carry (label="..."). */
function createButtonLiteralLabels(source: string): string[] {
  const out: string[] = [];
  for (const m of source.matchAll(/<CreateButton\b/g)) {
    const tag = source.slice(m.index, tagEnd(source, m.index) + 1);
    const label = tag.match(/\blabel="([^"]*)"/);
    if (label) out.push(label[1]);
  }
  return out;
}

/** The translation keys a plain <Button>'s text reads. */
function buttonLabels(source: string): string[] {
  const out: string[] = [];
  for (const m of source.matchAll(/<Button\b/g)) {
    const end = tagEnd(source, m.index);
    const close = source.indexOf("</Button>", end);
    if (close < 0) continue;
    const body = source.slice(end + 1, close);
    if (body.includes("<Button")) continue;
    for (const k of body.matchAll(/\b(?:t|translate)\(\s*"([^"]+)"/g)) out.push(k[1]);
  }
  return out;
}

/** A plus icon, drawn in a Button's opening tag (leftSection) or its body. */
const PLUS_ICON = /<(?:Plus|IconPlus|CirclePlus|PlusCircle)\b/;

/** The text of each plain <Button> or <Menu.Item> that draws a plus icon: a translation key as
 * "key:<key>", literal text as itself. */
function plusButtonTexts(source: string): string[] {
  const out: string[] = [];
  for (const m of source.matchAll(/<(Button|Menu\.Item)\b/g)) {
    const end = tagEnd(source, m.index);
    const tag = source.slice(m.index, end + 1);
    if (tag.endsWith("/>")) continue;
    const close = source.indexOf(`</${m[1]}>`, end);
    if (close < 0) continue;
    const body = source.slice(end + 1, close);
    if (body.includes(`<${m[1]}`)) continue;
    if (!PLUS_ICON.test(tag) && !PLUS_ICON.test(body)) continue;
    for (const k of body.matchAll(/\b(?:t|translate)\(\s*"([^"]+)"/g)) out.push(`key:${k[1]}`);
    const literal = body
      .replace(/\{[^{}]*\}/g, "")
      .replace(/<[^>]*>/g, "")
      .trim();
    if (literal) out.push(literal);
  }
  return out;
}

/** True when the element carrying data-testid is a CreateButton. */
function drawnByCreateButton(source: string, testId: string): boolean {
  const at = source.indexOf(`data-testid="${testId}"`);
  if (at < 0) return false;
  return source.lastIndexOf("<CreateButton", at) > source.lastIndexOf("<Button", at);
}

const BARE = /^(?:\+|(?:Add|New|Create)\b)/;

/** A create verb at the start of a label. */
const VERB = /^(?:Add|New|Create)\b/;

describe("the create-button rules fail what they are meant to fail", () => {
  it("finds a page head create action drawn by a plain Button", () => {
    const src = `<PageCommand description={t("pageCommands.addTag")} docs="x"><Button>{t("a.b")}</Button></PageCommand>
      <PageCommand description={t("pageCommands.erd")} docs="x"><Button>x</Button></PageCommand>`;
    const found = createCommands(src);
    expect(found).toHaveLength(1);
    expect(found[0].body.includes("<CreateButton")).toBe(false);
  });

  it("finds the invite action as a create action", () => {
    const src = `<PageCommand description={t("pageCommands.invite")} docs="x"><Button>{t("a.b")}</Button></PageCommand>
      <PageCommand description={t("pageCommands.inviteHelp")} docs="x"><Button>x</Button></PageCommand>`;
    expect(createCommands(src)).toHaveLength(1);
  });

  it("finds a create action whose description is a multi-line call", () => {
    const src = `<PageCommand
      description={translate(
        viewsOnly ? "pageCommands.addView" : "tablesPage.addViewTitle",
      )}
      docs="x"
    ><CreateButton label={translate("tablesPage.addView")} /></PageCommand>`;
    const found = createCommands(src);
    expect(found).toHaveLength(1);
    expect(found[0].body.includes("<CreateButton")).toBe(true);
  });

  it("reads CreateButton and Button labels", () => {
    expect(createButtonLabels(`<CreateButton open={o} label={t("tagsTab.addTag")} />`)).toEqual([
      "tagsTab.addTag",
    ]);
    expect(createButtonLiteralLabels(`<CreateButton label="Add offer" />`)).toEqual(["Add offer"]);
    expect(buttonLabels(`<Button onClick={go}>{t("x.newThing")}</Button>`)).toEqual(["x.newThing"]);
  });

  it("rejects a label that is not the bare noun", () => {
    for (const bad of ["+ Table", "Add secret", "New environment", "Create user", "Add"])
      expect(BARE.test(bad)).toBe(true);
    for (const good of ["Environment", "Address", "Newsletter", "Creator"])
      expect(BARE.test(good)).toBe(false);
  });

  it("reads the text of a plain Button that draws a plus, in its tag or its body", () => {
    expect(
      plusButtonTexts(
        `<Button leftSection={<Plus size={13} />} onClick={go}>{t("x.add")}</Button>`,
      ),
    ).toEqual(["key:x.add"]);
    expect(plusButtonTexts(`<Menu.Item leftSection={<IconPlus />}>New view</Menu.Item>`)).toEqual([
      "New view",
    ]);
    expect(plusButtonTexts(`<Button><Plus size={12} /> Create user</Button>`)).toEqual([
      "Create user",
    ]);
    expect(plusButtonTexts(`<Button onClick={go}>{t("x.add")}</Button>`)).toEqual([]);
    expect(VERB.test("Add offer")).toBe(true);
    expect(VERB.test("Offer")).toBe(false);
  });

  it("tells a CreateButton from a Button by its test id", () => {
    expect(drawnByCreateButton(`<CreateButton data-testid="a" label="x" />`, "a")).toBe(true);
    expect(drawnByCreateButton(`<CreateButton /><Button data-testid="a">`, "a")).toBe(false);
  });
});

describe("every create button reads + <Thing> through CreateButton", () => {
  const files = sources(SRC).map((path) => ({
    file: relative(SRC, path),
    source: readFileSync(path, "utf8"),
  }));
  const en = english();

  it("a page head's create action holds a CreateButton", () => {
    const offenders = files
      .filter(({ file }) => !NOT_YET_CONVERTED.has(file))
      .flatMap(({ file, source }) =>
        createCommands(source)
          .filter(({ body }) => !body.includes("<CreateButton"))
          .map(({ tag }) => `${file}: ${tag.match(CREATE_COMMAND)?.[0]}`),
      );
    expect(offenders).toEqual([]);
  });

  it("the not-yet-converted list only shrinks", () => {
    const byFile = new Map(files.map(({ file, source }) => [file, source]));
    const converted = [...NOT_YET_CONVERTED].filter((file) => {
      const source = byFile.get(file);
      return (
        source === undefined ||
        createCommands(source).every(({ body }) => body.includes("<CreateButton"))
      );
    });
    expect(converted, "converted (or gone): take them off NOT_YET_CONVERTED").toEqual([]);
  });

  it("the admin pages' create buttons in tabs and panels are CreateButtons", () => {
    const byFile = new Map(files.map(({ file, source }) => [file, source]));
    const offenders = IN_PANEL.filter(
      ([file, id]) => !drawnByCreateButton(byFile.get(file) ?? "", id),
    );
    expect(offenders).toEqual([]);
  });

  it("a CreateButton's label is the bare noun", () => {
    const offenders = files.flatMap(({ file, source }) =>
      createButtonLabels(source)
        .filter((key) => {
          const text = en.get(key);
          return text === undefined || BARE.test(text);
        })
        .map((key) => `${file}: ${key} = ${en.get(key)}`)
        .concat(
          createButtonLiteralLabels(source)
            .filter((text) => BARE.test(text))
            .map((text) => `${file}: ${text}`),
        ),
    );
    expect(offenders).toEqual([]);
  });

  it("no button puts a verb next to its plus", () => {
    const offenders = files.flatMap(({ file, source }) =>
      plusButtonTexts(source)
        .map((text) =>
          text.startsWith("key:")
            ? { key: text.slice(4), text: en.get(text.slice(4)) }
            : { key: "", text },
        )
        .filter(({ text }) => text !== undefined && VERB.test(text))
        .map(({ key, text }) => `${file}: ${key ? `${key} = ` : ""}${text}`),
    );
    expect(offenders).toEqual([]);
  });

  // It makes no object: it clears the one under way. REQ-2465 names the button so.
  const NAMED_BY_REQUIREMENT = new Set(["agents.newConversation"]);

  it("no button reads New <thing>", () => {
    const offenders = files.flatMap(({ file, source }) =>
      buttonLabels(source)
        .filter((key) => !NAMED_BY_REQUIREMENT.has(key))
        .filter((key) => en.get(key)?.startsWith("New "))
        .map((key) => `${file}: ${key} = ${en.get(key)}`),
    );
    expect(offenders).toEqual([]);
  });
});
