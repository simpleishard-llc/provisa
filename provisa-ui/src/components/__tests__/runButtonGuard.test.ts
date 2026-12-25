// Copyright (c) 2026 Kenneth Stott
// Canary: 0c7be2f4-83d1-4b6e-a1c9-4e2a7d95b310
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2114, REQ-2115: Polly presses a button that changes something only on the person's yes, and a
// button that runs, sends or executes what a page holds may change something whatever its text says.
// So every such button carries data-changes: "true", or "false" where pressing it only opens or
// closes something. A new one that carries neither fails here.

// @vitest-environment node
import { describe, expect, it } from "vitest";
import { readFileSync, readdirSync, statSync } from "node:fs";
import { join, relative, resolve } from "node:path";
import { unmarkedRuns } from "./runButtonRules";
import { LIBRARY_RUN_BUTTONS } from "../../mcp/uiActions";

const SRC = resolve(__dirname, "../..");
const EN = join(SRC, "i18n/locales/en");

type Texts = { [key: string]: string | Texts };
const TEXTS: Texts = Object.assign(
  {},
  ...readdirSync(EN).map((name) => JSON.parse(readFileSync(join(EN, name), "utf8")) as Texts),
);

function english(key: string): string | undefined {
  let at: string | Texts | undefined = TEXTS;
  for (const part of key.split(".")) at = typeof at === "object" ? at[part] : undefined;
  return typeof at === "string" ? at : undefined;
}

function componentFiles(dir: string): string[] {
  return readdirSync(dir).flatMap((name) => {
    const path = join(dir, name);
    if (statSync(path).isDirectory()) return name === "__tests__" ? [] : componentFiles(path);
    return name.endsWith(".tsx") && !name.includes(".test.") ? [path] : [];
  });
}

describe("the run-button rule fails what it is meant to fail", () => {
  const names = (source: string) => unmarkedRuns("S.tsx", source, english).map((r) => r.name);

  it("a button named Run, Send or Execute, by its words, its label or the Run shortcut", () => {
    expect(names(`const x = <Button onClick={go}>{t("odataPage.run")}</Button>;`)).toEqual(["Run"]);
    expect(names(`const x = <Button>{busy ? t("a.b") : t("grpcPage.send")}</Button>;`)).toEqual([
      "▶ Send",
    ]);
    expect(names(`const x = <ActionIcon aria-label={t("graphFrame.run")} />;`)).toEqual(["Run"]);
    expect(names(`const x = <button>Execute it</button>;`)).toEqual(["Execute it"]);
    expect(
      names(`const x = <ShortcutActionIcon shortcut="run" label={t("nlPage.ask")} />;`),
    ).toEqual(["the Run shortcut"]);
  });

  it("a button of another name that draws the Play icon", () => {
    expect(
      names(`const x = <Button leftSection={<Play />}>{t("sqlModelingModal.run")}</Button>;`),
    ).toEqual(["the Play icon"]);
    expect(names(`const x = <ActionIcon>{on ? <Pause /> : <Play />}</ActionIcon>;`)).toEqual([
      "the Play icon",
    ]);
  });

  it("but not one that is marked, nor one of another name", () => {
    expect(names(`const x = <Button data-changes="true">Run</Button>;`)).toEqual([]);
    expect(names(`const x = <Button data-changes="false">Run in background</Button>;`)).toEqual([]);
    expect(names(`const x = <Button>{t("chatPanel.submit")}</Button>;`)).toEqual([]);
    expect(names(`const x = <Text>Run</Text>;`)).toEqual([]);
  });

  it("a hover bar's button marked by an attribute it does not draw", () => {
    expect(names(`const x = <HoverBarButton label="Run" data-changes="true" />;`)).toEqual(["Run"]);
    expect(names(`const x = <HoverBarButton label="Run" changes />;`)).toEqual([]);
  });
});

describe("the app", () => {
  it("marks every Run, Send and Execute button", () => {
    const found = componentFiles(SRC).flatMap((path) =>
      unmarkedRuns(path, readFileSync(path, "utf8"), english).map(
        ({ line, name }) => `${relative(SRC, path)}:${line} "${name}" carries no data-changes`,
      ),
    );
    expect(found).toEqual([]);
  });

  it("names the libraries' own run buttons by a class the installed library draws", () => {
    const modules = resolve(SRC, "../node_modules");
    const drawn: Record<string, string> = {
      ".graphiql-execute-button": "@graphiql/react/dist/components/execute-button/index.js",
      ".cs-button--send": "@chatscope/chat-ui-kit-styles/dist/default/styles.min.css",
    };
    expect([...LIBRARY_RUN_BUTTONS].sort()).toEqual(Object.keys(drawn).sort());
    for (const [selector, file] of Object.entries(drawn))
      expect(readFileSync(join(modules, file), "utf8")).toContain(selector.slice(1));
  });
});
