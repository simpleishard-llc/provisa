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
// closes something. A new one that carries neither fails here. So does a button whose press sends a
// change through the API client or a GraphQL mutation (REQ-2471 review 2: the agent approval's Save
// and a waiting question's Do it were unmarked), unless it submits a form or sits in its footer;
// through a hook of src/hooks that wraps one, or a request with a changing method made in the
// component; or through a handler handed down as a prop, from any file of the app (review 3: a
// trigger's enable button was unmarked). So does a control (a switch, a picker) whose change sends
// one.

// @vitest-environment node
import { describe, expect, it } from "vitest";
import { readFileSync, readdirSync, statSync } from "node:fs";
import { join, relative, resolve } from "node:path";
import {
  changingCalls,
  changingHooks,
  handedProps,
  parseChangeFile,
  unmarkedChanges,
  unmarkedRuns,
  type ChangeSources,
} from "./runButtonRules";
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

/** Every module under `dir`, at any depth, but tests. */
function sourceFiles(dir: string): string[] {
  return readdirSync(dir).flatMap((name) => {
    const path = join(dir, name);
    if (statSync(path).isDirectory()) return name === "__tests__" ? [] : sourceFiles(path);
    return /\.(ts|tsx)$/.test(name) && !name.includes(".test.") && !name.endsWith(".d.ts")
      ? [path]
      : [];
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

describe("the change rule fails what it is meant to fail", () => {
  const API = "/app/src/api";
  const changing = changingCalls({
    [`${API}/things`]: [
      `function call(path: string, method = "GET") { return fetch(path, { method }); }`,
      `export function saveThing() { return call("t", "PUT"); }`,
      `export function dropThing() { return fetch("t", { method: "DELETE" }); }`,
      `export const keepThing = () => saveThing();`,
      `export function readThing() { return call("t"); }`,
    ].join("\n"),
    [`${API}/more`]: `import { saveThing } from "./things";\nexport function again() { return saveThing(); }`,
  });
  const sources: ChangeSources = { changing, hooks: new Map(), props: new Map() };
  const lines = (source: string) =>
    unmarkedChanges("/app/src/pages/S.tsx", source, sources).map((r) => r.line);
  const imports = `import { saveThing, dropThing, keepThing, readThing } from "../api/things";\nimport { again } from "../api/more";\n`;

  it("finds each function of the client that sends a change, through the ones it calls", () => {
    expect([...changing.get(`${API}/things`)!].sort()).toEqual([
      "dropThing",
      "keepThing",
      "saveThing",
    ]);
    expect([...changing.get(`${API}/more`)!]).toEqual(["again"]);
  });

  it("a button whose press reaches one, itself or through a function of the file", () => {
    expect(lines(`${imports}const x = <Button onClick={() => saveThing()}>Save</Button>;`)).toEqual(
      [3],
    );
    expect(
      lines(`${imports}function go() { void again(); }\nconst x = <ActionIcon onClick={go} />;`),
    ).toEqual([4]);
    expect(
      lines(
        `${imports}const go = useCallback(() => dropThing(), []);\nconst x = <Menu.Item onClick={go}>Drop</Menu.Item>;`,
      ),
    ).toEqual([4]);
    expect(
      lines(
        `${imports}const [save] = useMutation(Q);\nconst x = <Button onClick={() => save()}>Save</Button>;`,
      ),
    ).toEqual([4]);
  });

  it("but not one that is marked, submits, sits in a form's footer or only reads", () => {
    expect(
      lines(`${imports}const x = <Button data-changes="true" onClick={keepThing}>Keep</Button>;`),
    ).toEqual([]);
    expect(
      lines(`${imports}const x = <Button type="submit" onClick={keepThing}>Keep</Button>;`),
    ).toEqual([]);
    expect(
      lines(
        `${imports}const x = <FormFooter><Button onClick={keepThing}>Keep</Button></FormFooter>;`,
      ),
    ).toEqual([]);
    expect(lines(`${imports}const x = <Button onClick={readThing}>Read</Button>;`)).toEqual([]);
  });
});

describe("the change rule follows hooks, requests of a component's own and handed handlers", () => {
  const API = "/app/src/api";
  const HOOKS = "/app/src/hooks";
  const changing = changingCalls({
    [`${API}/things`]: `export function saveThing() { return fetch("t", { method: "PUT" }); }`,
  });
  const hooks = changingHooks(
    {
      [`${HOOKS}/useThings`]: [
        `import { saveThing } from "../api/things";`,
        `export function useToggle() {`,
        `  const [toggle, { loading }] = useMutation(Q);`,
        `  return { toggle: async (id: string) => toggle({ variables: { id } }), loading };`,
        `}`,
        `export function useSave() { return { save: saveThing, refetch: () => null }; }`,
        `export function useRun() { const [run] = useMutation(Q); return async () => run(); }`,
        `export function useBoth() { const t = useToggle(); return { ...t, also: useSave().save }; }`,
        `export function useRead() { return { read: () => fetch("t") }; }`,
      ].join("\n"),
    },
    changing,
  );
  const sources: ChangeSources = { changing, hooks, props: new Map() };
  const imports = `import { useToggle, useSave, useRun, useBoth, useRead } from "../hooks/useThings";\n`;
  const lines = (source: string) =>
    unmarkedChanges("/app/src/pages/S.tsx", source, sources).map((r) => r.line);

  it("finds what each hook's value holds that sends a change", () => {
    const of = hooks.get(`${HOOKS}/useThings`)!;
    expect([...of.get("useToggle")!]).toEqual(["toggle"]);
    expect([...of.get("useSave")!]).toEqual(["save"]);
    expect([...of.get("useRun")!]).toEqual(["*"]);
    expect([...of.get("useBoth")!].sort()).toEqual(["also", "toggle"]);
    expect(of.has("useRead")).toBe(false);
  });

  it("a button that presses a hook's function that sends a change", () => {
    const pressed = (setup: string, press: string) =>
      lines(`${imports}${setup}\nconst x = <ActionIcon onClick={${press}} />;`);
    expect(pressed(`const { toggle: flip } = useToggle();`, `() => flip("a")`)).toEqual([3]);
    expect(pressed(`const t = useToggle();`, `() => t.toggle("a")`)).toEqual([3]);
    expect(pressed(`const run = useRun();`, `run`)).toEqual([3]);
    expect(pressed(`const { also } = useBoth();`, `also`)).toEqual([3]);
  });

  it("but not one that presses what of it only reads", () => {
    const pressed = (setup: string, press: string) =>
      lines(`${imports}${setup}\nconst x = <Button onClick={${press}} />;`);
    expect(pressed(`const { loading, toggle } = useToggle();`, `() => loading`)).toEqual([]);
    expect(pressed(`const { refetch } = useSave();`, `refetch`)).toEqual([]);
    expect(pressed(`const t = useToggle();`, `() => t.loading`)).toEqual([]);
    expect(pressed(`const { read } = useRead();`, `read`)).toEqual([]);
  });

  it("a button whose press makes a request with a changing method itself", () => {
    expect(
      lines(`const x = <Button onClick={() => fetch("u", { method: "POST" })}>Go</Button>;`),
    ).toEqual([1]);
    expect(
      lines(
        `async function go() { await fetch("u", { method: "DELETE" }); }\nconst x = <Button onClick={go} />;`,
      ),
    ).toEqual([2]);
    expect(lines(`const x = <Button onClick={() => fetch("u")}>Go</Button>;`)).toEqual([]);
  });

  it("a request whose method a condition picks, not an object that only names a method", () => {
    expect(
      lines(
        `const x = <Button onClick={() => fetch("u", { method: isNew ? "POST" : "PUT" })}>Go</Button>;`,
      ),
    ).toEqual([1]);
    expect(
      lines(
        `const x = <Button onClick={() => request("u", { method: m ?? "DELETE" })}>Go</Button>;`,
      ),
    ).toEqual([1]);
    expect(
      lines(`const x = <Select onChange={(v) => setForm({ ...form, method: v ?? "POST" })} />;`),
    ).toEqual([]);
  });

  it("reads a hook module drawn with JSX, and a hook module's plain function that sends", () => {
    const changed = changingCalls(
      {
        [`${HOOKS}/useDialog`]: [
          `export function dropIt() { return fetch("t", { method: "DELETE" }); }`,
          `export function useDialog() {`,
          `  const [run] = useMutation(Q);`,
          `  return { open: () => <Modal />, go: () => run() };`,
          `}`,
        ].join("\n"),
      },
      new Set([`${HOOKS}/useDialog`]),
    );
    expect([...changed.get(`${HOOKS}/useDialog`)!]).toEqual(["dropIt"]);
    const of = changingHooks(
      {
        [`${HOOKS}/useDialog`]: [
          `export function useDialog() {`,
          `  const [run] = useMutation(Q);`,
          `  return { open: () => <Modal />, go: () => run() };`,
          `}`,
        ].join("\n"),
      },
      new Map(),
      new Set([`${HOOKS}/useDialog`]),
    );
    expect([...of.get(`${HOOKS}/useDialog`)!.get("useDialog")!]).toEqual(["go"]);
  });

  it("a control whose change sends one, unless it is marked", () => {
    expect(
      lines(`${imports}const { toggle } = useToggle();\nconst x = <Switch onChange={toggle} />;`),
    ).toEqual([3]);
    expect(
      lines(
        `${imports}const { toggle } = useToggle();\nconst x = <Select data-changes="true" onChange={toggle} />;`,
      ),
    ).toEqual([]);
    expect(lines(`${imports}const x = <Switch onChange={(e) => setOn(e)} />;`)).toEqual([]);
  });

  it("a button that presses a handler handed down, through every hand it passes", () => {
    const files = [
      parseChangeFile(
        "/app/src/pages/Page.tsx",
        `${imports.replace("../", "../")}import { Row } from "./Row";\nexport function Page() { const { toggle } = useToggle(); return <Row onFlip={toggle} onOpen={() => null} />; }`,
      ),
      parseChangeFile(
        "/app/src/pages/Row.tsx",
        `import Cell from "./Cell";\nexport function Row({ onFlip, onOpen }: P) { return <><Cell go={onFlip} /><Button onClick={onOpen} /></>; }\nexport function Other({ onFlip }: P) { return <Button onClick={onFlip} />; }`,
      ),
      parseChangeFile(
        "/app/src/pages/Cell.tsx",
        `export default function Cell(props: P) { return <ActionIcon onClick={() => props.go()} />; }`,
      ),
    ];
    const known = new Set(files.map((f) => f.file.replace(/\.tsx$/, "")));
    const resolveModule = (spec: string) => (known.has(spec) ? spec : undefined);
    const props = handedProps(files, { changing, hooks }, resolveModule);
    expect(props.get("/app/src/pages/Row")?.get("Row")).toEqual(new Set(["onFlip"]));
    expect(props.get("/app/src/pages/Cell")?.get("default")).toEqual(new Set(["go"]));
    const found = files.flatMap((f) =>
      unmarkedChanges(f.file, f.sf.getFullText(), { changing, hooks, props }, resolveModule).map(
        (r) => `${f.file.split("/").pop()}:${r.line}`,
      ),
    );
    // Row's own button opens; Other is handed nothing that sends.
    expect(found).toEqual(["Cell.tsx:1"]);
  });
});

describe("the change rule follows object props, picked components, spreads and fields left", () => {
  // Review 4 (R1-ter): an agent's setting saved through `of.onSetting`, handed in one object to a
  // block picked from a map, whose field took its onBlur from a spread object, went unmarked.
  const API = "/app/src/api";
  const changing = changingCalls({
    [`${API}/things`]: `export function saveThing() { return fetch("t", { method: "PUT" }); }`,
  });
  const hooks = new Map();
  const imports = `import { saveThing } from "../api/things";\n`;
  const sources: ChangeSources = { changing, hooks, props: new Map() };
  const lines = (source: string) =>
    unmarkedChanges("/app/src/pages/S.tsx", source, sources).map((r) => r.line);
  const app = (sources: Record<string, string>) => {
    const files = Object.entries(sources).map(([name, source]) =>
      parseChangeFile(`/app/src/pages/${name}.tsx`, source),
    );
    const known = new Set(files.map((f) => f.file.replace(/\.tsx$/, "")));
    const resolveModule = (spec: string) => (known.has(spec) ? spec : undefined);
    const props = handedProps(files, { changing, hooks }, resolveModule);
    const found = files.flatMap((f) =>
      unmarkedChanges(f.file, f.sf.getFullText(), { changing, hooks, props }, resolveModule).map(
        (r) => `${f.file.split("/").pop()}:${r.line}`,
      ),
    );
    return { props, found };
  };

  it("a field whose leaving sends a change, unless it is marked", () => {
    expect(lines(`${imports}const x = <TextInput onBlur={() => saveThing()} />;`)).toEqual([2]);
    expect(
      lines(`${imports}const x = <TextInput data-changes="true" onBlur={() => saveThing()} />;`),
    ).toEqual([]);
    expect(lines(`const x = <TextInput onBlur={() => setOpen(false)} />;`)).toEqual([]);
  });

  it("an attribute an object spread into an element gives, and the mark it gives", () => {
    const typed = (mark: string) =>
      `${imports}function F() { const typed = { ${mark}onBlur: () => saveThing() };\nreturn <TextInput {...typed} />; }`;
    expect(lines(typed(""))).toEqual([3]);
    expect(lines(typed(`"data-changes": "true", `))).toEqual([]);
  });

  it("a handler carried in an object prop, through a component picked from a map", () => {
    const { props, found } = app({
      Page: `${imports}import { Blocks } from "./Blocks";\nexport function Page() { const save = (v: string) => saveThing(); const of = { onSave: (v: string) => save(v), onOpen: () => null }; return <><Blocks of={of} /><Blocks of={{ ...of, held: true }} /></>; }`,
      Blocks: `import { Field } from "./Field";\nfunction Setting({ of }: P) { return <Field onDone={() => of.onSave("x")} />; }\nfunction Open({ of }: P) { return <Button onClick={of.onOpen} />; }\nconst BLOCKS = { setting: Setting, open: Open };\nexport function Blocks({ of }: Q) { return <>{kinds.map((k) => { const Draw = BLOCKS[k]; return <Draw of={of} />; })}</>; }`,
      Field: `export function Field({ onDone }: R) { return <TextInput onBlur={onDone} />; }`,
    });
    expect(props.get("/app/src/pages/Blocks")?.get("Blocks")).toEqual(new Set(["of.onSave"]));
    expect(props.get("/app/src/pages/Blocks")?.get("Setting")).toEqual(new Set(["of.onSave"]));
    expect(props.get("/app/src/pages/Field")?.get("Field")).toEqual(new Set(["onDone"]));
    // Open is handed only what opens.
    expect(found).toEqual(["Field.tsx:1"]);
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

  it("marks every button and control whose press or change sends a change", () => {
    const modulesIn = (dir: string) =>
      Object.fromEntries(
        sourceFiles(dir).map((path) => [
          path.replace(/\.(ts|tsx)$/, ""),
          readFileSync(path, "utf8"),
        ]),
      );
    // The API client and every hook module: src/hooks and a use* module beside its page. A plain
    // function of src/hooks (removeFavorite) sends as the API client's do.
    const all = modulesIn(SRC);
    const hookModules = Object.fromEntries(
      Object.entries(all).filter(
        ([path]) => path.startsWith(join(SRC, "hooks") + "/") || /\/use[A-Z][^/]*$/.test(path),
      ),
    );
    const tsx = new Set(componentFiles(SRC).map((path) => path.replace(/\.tsx$/, "")));
    const changing = changingCalls(
      { ...modulesIn(join(SRC, "api")), ...modulesIn(join(SRC, "hooks")) },
      tsx,
    );
    const hooks = changingHooks(hookModules, changing, tsx);
    const files = componentFiles(SRC).map((path) =>
      parseChangeFile(path, readFileSync(path, "utf8")),
    );
    const known = new Set(sourceFiles(SRC).map((path) => path.replace(/\.(ts|tsx)$/, "")));
    const resolveModule = (spec: string) =>
      known.has(spec) ? spec : known.has(join(spec, "index")) ? join(spec, "index") : undefined;
    const props = handedProps(files, { changing, hooks }, resolveModule);
    const found = files.flatMap((f) =>
      unmarkedChanges(f.file, f.sf.getFullText(), { changing, hooks, props }, resolveModule).map(
        ({ line, name }) =>
          `${relative(SRC, f.file)}:${line} ${name} sends a change, no data-changes`,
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
