// Copyright (c) 2026 Kenneth Stott
// Canary: ad6981c5-c121-4a7c-b000-61d5812862da
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2277 rule 17: what the shortcut guard reads in a source file. A keyboard shortcut is bound
// only through the shortcut registry (components/shortcut), whose button shows the shortcut it
// binds; a key name is written only by the registry, so it matches the viewer's OS.

export type ShortcutRule = "raw-key-binding" | "hard-coded-key-label";

export interface ShortcutViolation {
  rule: ShortcutRule;
  line: number;
  text: string;
}

/** The registry itself, and the dialog keys it is built from (REQ-2369). */
export const REGISTRY_FILES: readonly string[] = [
  "components/shortcut/shortcuts.ts",
  "components/shortcut/ShortcutButton.tsx",
  "components/modal/modalKeys.ts",
];

const RAW_BINDINGS: readonly RegExp[] = [
  // A keydown handler that tests a modifier and a key itself.
  /\.(metaKey|ctrlKey)\b.*\.key\s*===?|\.key\s*===?.*\.(metaKey|ctrlKey)\b/,
  // Mantine's hotkey hooks, called around the registry.
  /\b(useHotkeys|getHotkeyHandler)\s*\(/,
  // A CodeMirror keymap entry with a modifier written out.
  /\bkey:\s*["'`](Mod|Ctrl|Cmd|Meta|Alt|Shift)-/,
  // The registry's binding hook, used without the button that shows the shortcut.
  /\buseShortcut\s*\(/,
];

const KEY_LABEL = /[⌘⌥⇧⌃]|\b(Ctrl|Cmd)\+/;

function isComment(line: string): boolean {
  const s = line.trim();
  return s.startsWith("//") || s.startsWith("*") || s.startsWith("/*") || s.startsWith("{/*");
}

/** The violations in one TypeScript source file (path relative to src/). */
export function checkShortcutSource(file: string, source: string): ShortcutViolation[] {
  if (REGISTRY_FILES.includes(file)) return [];
  const out: ShortcutViolation[] = [];
  source.split("\n").forEach((text, i) => {
    if (isComment(text)) return;
    if (RAW_BINDINGS.some((re) => re.test(text))) {
      out.push({ rule: "raw-key-binding", line: i + 1, text: text.trim() });
    }
    if (KEY_LABEL.test(text)) {
      out.push({ rule: "hard-coded-key-label", line: i + 1, text: text.trim() });
    }
  });
  return out;
}

function strings(value: unknown, path: string, out: [string, string][]) {
  if (typeof value === "string") out.push([path, value]);
  else if (value && typeof value === "object") {
    for (const [k, v] of Object.entries(value)) strings(v, path ? `${path}.${k}` : k, out);
  }
}

/** The English catalog strings that write a key name themselves. */
export function checkCatalog(json: string): ShortcutViolation[] {
  const all: [string, string][] = [];
  strings(JSON.parse(json), "", all);
  return all
    .filter(([, v]) => KEY_LABEL.test(v))
    .map(([k, v]) => ({ rule: "hard-coded-key-label" as const, line: 0, text: `${k}: ${v}` }));
}

/**
 * The tag of the JSX element that carries `data-testid="<testId>"`, or null when no element does.
 */
export function elementTagWithTestId(source: string, testId: string): string | null {
  const at = source.indexOf(`data-testid="${testId}"`);
  if (at < 0) return null;
  // Walk back to the element's own "<Tag": one outside any {expression} of its other props, so an
  // icon element in a leftSection={...} before the attribute is not taken for it.
  let depth = 0;
  for (let i = at - 1; i >= 0; i--) {
    const c = source[i];
    if (c === "}") depth++;
    else if (c === "{") depth--;
    else if (c === "<" && depth === 0) {
      const m = /^<([A-Za-z][\w.]*)/.exec(source.slice(i));
      if (m) return m[1];
    }
  }
  return null;
}
