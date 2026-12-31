// Copyright (c) 2026 Kenneth Stott
// Canary: a5063c55-53b0-4307-82ac-20e454ffac79
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// A form field whose value is a script: the app's code editor (the same CodeMirror and theme as
// the Data Science and Lineage editors) under a field label, with line numbers and highlighting,
// growing with its content. Its value and onChange are a Textarea's: the text, whole.

// Requirements: REQ-1984, REQ-2225, REQ-2115, REQ-1993

import { useMemo, type ReactNode } from "react";
import { Input, useMantineColorScheme } from "@mantine/core";
import CodeMirror, { EditorView } from "@uiw/react-codemirror";
import { oneDark } from "@codemirror/theme-one-dark";
import { StreamLanguage } from "@codemirror/language";
import { json } from "@codemirror/lang-json";
import { python } from "@codemirror/lang-python";
import { PostgreSQL, sql } from "@codemirror/lang-sql";
import { yaml } from "@codemirror/lang-yaml";
import { turtle } from "@codemirror/legacy-modes/mode/turtle";
import { javascript } from "@codemirror/legacy-modes/mode/javascript";
import { go } from "@codemirror/legacy-modes/mode/go";
import { rust } from "@codemirror/legacy-modes/mode/rust";
import { codeFieldMark, type CodeFieldName } from "../mcp/codeFields";
import { markdownMode } from "./markdownMode";
import { semanticSql, type CompletedTable } from "./semanticSql";

const turtleLanguage = StreamLanguage.define(turtle);
const javascriptLanguage = StreamLanguage.define(javascript);
const goLanguage = StreamLanguage.define(go);
const rustLanguage = StreamLanguage.define(rust);
const markdownLanguage = StreamLanguage.define(markdownMode);

/** The languages a code field highlights: a connector's script (Python), a code host's Compose
 * file and an OpenAPI spec (YAML or JSON), a statement in semantic SQL, or in a source's own
 * (`nativeSql`), a reasoner's axioms (Turtle), and
 * REQ-1993's code entered in a code source's form (Python, JavaScript, Go or Rust), and REQ-2185's
 * document written in the Library (Markdown). */
const LANGUAGES = {
  python,
  yaml,
  json,
  sql: semanticSql,
  nativeSql: () => sql({ dialect: PostgreSQL }),
  turtle: () => turtleLanguage,
  javascript: () => javascriptLanguage,
  go: () => goLanguage,
  rust: () => rustLanguage,
  markdown: () => markdownLanguage,
} as const;
export type CodeLanguage = keyof typeof LANGUAGES;

interface EditorProps {
  value: string;
  language: CodeLanguage;
  /** The tables a `sql` statement can name, which the editor offers with their columns. */
  tables?: readonly CompletedTable[];
  /** Its accessible name, on the editor's textbox. */
  name: CodeFieldName;
  /** Absent, the code is shown and not edited. */
  onChange?: (value: string) => void;
  placeholder?: string;
  /** It takes the height of the box it is in, and grows with it, instead of its own. */
  fill?: boolean;
  /** Leaving the editor (a required field marks itself empty from then on). */
  onBlur?: () => void;
  /** Its typing surface, focused when a required field is pressed empty. */
  inputRef?: (el: HTMLElement | null) => void;
  "data-testid"?: string;
}

/** The editor itself: CodeMirror in the app's theme, with line numbers and highlighting. */
function CodeEditor({
  value,
  language,
  tables,
  name,
  onChange,
  placeholder,
  fill = false,
  onBlur,
  inputRef,
  "data-testid": testId,
}: EditorProps) {
  const { colorScheme } = useMantineColorScheme();
  // REQ-2115: marked with its name and language, so Polly reads and fills it (mcp/codeFields.ts).
  // By value: a caller builds the name on every render, and only a change reconfigures the editor.
  const nameKey = JSON.stringify(name);
  const extensions = useMemo(
    () => [
      language === "sql" ? semanticSql(tables) : LANGUAGES[language](),
      EditorView.lineWrapping,
      codeFieldMark(JSON.parse(nameKey) as CodeFieldName, language),
    ],
    [language, tables, nameKey],
  );
  const readOnly = onChange === undefined;
  return (
    <CodeMirror
      value={value}
      onChange={readOnly ? undefined : (text) => onChange(text)}
      extensions={extensions}
      // The toggle only ever writes "light"/"dark" (theme/ColorSchemeToggle.tsx), as in
      // LineagePage: CodeMirror's own theme is the light one.
      theme={colorScheme === "light" ? undefined : oneDark}
      readOnly={readOnly}
      placeholder={placeholder}
      editable={!readOnly}
      onBlur={onBlur}
      onCreateEditor={inputRef ? (view) => inputRef(view.contentDOM) : undefined}
      height={fill ? "100%" : undefined}
      minHeight={readOnly ? undefined : "9rem"}
      maxHeight={fill ? undefined : "36rem"}
      basicSetup={{ lineNumbers: true, highlightActiveLine: !readOnly, foldGutter: false }}
      style={{
        fontFamily: "var(--mantine-font-family-monospace)",
        fontSize: "0.85rem",
        border: "1px solid var(--mantine-color-default-border)",
        borderRadius: "var(--mantine-radius-sm)",
        overflow: "hidden",
        ...(fill ? { flex: "1 1 auto", minHeight: 0 } : {}),
      }}
      data-testid={testId}
    />
  );
}

type Props = {
  /** Text, or (from a FormField with help) a label node whose text `aria-labelledby` names. */
  label: ReactNode;
  "aria-labelledby"?: string;
  "aria-description"?: string;
  value: string;
  language: CodeLanguage;
  /** The tables a `sql` statement can name, which the editor offers with their columns. */
  tables?: readonly CompletedTable[];
  required?: boolean;
  /** False when the label draws the required mark itself (a FormField with help does). */
  withAsterisk?: boolean;
  /** The field's message under it: a required field left empty. With onBlur and ref, what
   * useRequiredFields' `.field(name)` spreads. */
  error?: ReactNode;
  onBlur?: () => void;
  ref?: (el: HTMLElement | null) => void;
  placeholder?: string;
  /** The editor fills the height of the box the field is in (a flex column), and grows with it. */
  fill?: boolean;
  "data-testid"?: string;
} & (
  | { readOnly?: false; onChange: (value: string) => void }
  | { readOnly: true; onChange?: (value: string) => void }
);

export function CodeEditorField({
  label,
  value,
  onChange,
  language,
  tables,
  required,
  withAsterisk,
  error,
  onBlur,
  ref,
  readOnly,
  placeholder,
  fill = false,
  "aria-labelledby": labelledBy,
  "aria-description": description,
  "data-testid": testId,
}: Props) {
  let name: CodeFieldName;
  if (labelledBy !== undefined) name = { labelledBy, description };
  else if (typeof label === "string") name = { label, description };
  else throw new Error("CodeEditorField: a label that is not text needs aria-labelledby");
  return (
    <Input.Wrapper
      label={label}
      required={required}
      withAsterisk={withAsterisk}
      error={error}
      style={
        fill
          ? { display: "flex", flexDirection: "column", flex: "1 1 auto", minHeight: 0 }
          : undefined
      }
    >
      <CodeEditor
        name={name}
        value={value}
        language={language}
        tables={tables}
        onChange={readOnly ? undefined : onChange}
        placeholder={placeholder}
        fill={fill}
        onBlur={onBlur}
        inputRef={ref}
        data-testid={testId}
      />
    </Input.Wrapper>
  );
}

// REQ-1984: a form read shows the code in the editor too, read-only, under the read row's label.
CodeEditorField.readValue = (p: Record<string, unknown>) =>
  p.value ? (
    <CodeEditor
      name={{ label: p.label as string }}
      value={p.value as string}
      language={p.language as CodeLanguage}
      data-testid={p["data-testid"] as string | undefined}
    />
  ) : null;
