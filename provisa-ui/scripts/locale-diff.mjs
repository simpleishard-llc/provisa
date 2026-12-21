#!/usr/bin/env node
// Copyright (c) 2026 Kenneth Stott
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// Diff/validate provisa-ui locale catalogs against their English source.
//
// Usage (from anywhere):
//   node provisa-ui/scripts/locale-diff.mjs <lng>            → JSON of keys needing translation
//   node provisa-ui/scripts/locale-diff.mjs <lng> --validate → key/placeholder parity (exit 1 on drift)
//   node provisa-ui/scripts/locale-diff.mjs <lng> --merge <translations.json>
//     → writes translated flat keys ({"<lng>/<ns>.json": {"<flatKey>": "<text>"}}, the shape the diff
//       prints) into the locale's catalogs and records their English in .tm.json; refuses a key
//       English does not have or a translation whose placeholders differ (exit 1).
//
// English is en.json, en/<ns>.json, and one table outside the catalogs: REQ-1795 (amended
// 2026-12-20, THE MEANINGS TABLE IS THE ONLY LIST) makes provisa/api/mcp/reply_emoji.json the
// English of chatPanel.replyEmoji.<key> (its rows' meanings; src/components/replyEmoji.ts adds them
// to the en bundle at runtime), so en/chatPanel.json carries no copy.
//
// TM sidecar: locales/<lng>/.tm.json maps "<lng>/<ns>.json::<flatKey>" (or "<lng>.json::<flatKey>")
// to the English string at translation time. A key is stale when its current English differs.

import fs from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";

const UI_ROOT = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "..");
export const LOCALES = path.join(UI_ROOT, "src", "i18n", "locales");
export const REPLY_EMOJI_TABLE = path.resolve(UI_ROOT, "..", "provisa", "api", "mcp", "reply_emoji.json");
export const REPLY_EMOJI_FILE = "chatPanel.json";
export const REPLY_EMOJI_PREFIX = "chatPanel.replyEmoji";

const readJson = (p) => JSON.parse(fs.readFileSync(p, "utf8"));

export function flatten(obj, prefix = "", out = {}) {
  for (const [k, v] of Object.entries(obj)) {
    const key = prefix ? `${prefix}.${k}` : k;
    if (v && typeof v === "object") flatten(v, key, out);
    else out[key] = String(v);
  }
  return out;
}

export const placeholders = (s) =>
  [...String(s).matchAll(/\{\{\s*[\w.]+\s*\}\}/g)].map((m) => m[0].replace(/\s/g, "")).sort();

/** The English catalogs, flat: [{ ns, flat }], ns null for the core en.json, else "<ns>.json". */
export function englishFiles({ locales = LOCALES, replyEmojiTable = REPLY_EMOJI_TABLE } = {}) {
  const files = [{ ns: null, flat: flatten(readJson(path.join(locales, "en.json"))) }];
  for (const f of fs.readdirSync(path.join(locales, "en")).sort()) {
    if (f.endsWith(".json") && !f.startsWith(".")) files.push({ ns: f, flat: flatten(readJson(path.join(locales, "en", f))) });
  }
  const chat = files.find((f) => f.ns === REPLY_EMOJI_FILE);
  if (!chat) throw new Error(`en/${REPLY_EMOJI_FILE} is missing; it holds ${REPLY_EMOJI_PREFIX}`);
  for (const row of readJson(replyEmojiTable)) {
    const key = `${REPLY_EMOJI_PREFIX}.${row.key}`;
    if (key in chat.flat) throw new Error(`en/${REPLY_EMOJI_FILE} carries ${key}; its English is ${replyEmojiTable}`);
    chat.flat[key] = row.meaning;
  }
  return files;
}

export const targetFile = (lng, ns) => (ns === null ? `${lng}.json` : `${lng}/${ns}`);

/** Every English string, keyed as the TM sidecar keys it: "<target file>::<flatKey>". */
export function englishByTmKey(lng, opts = {}) {
  const out = {};
  for (const { ns, flat } of englishFiles(opts)) {
    const target = targetFile(lng, ns);
    for (const [k, v] of Object.entries(flat)) out[`${target}::${k}`] = v;
  }
  return out;
}

const readTarget = (locales, target) => {
  const p = path.join(locales, target);
  return fs.existsSync(p) ? flatten(readJson(p)) : {}; // a locale may not have a namespace yet: all its keys are missing
};

/** Keys a locale needs translated: missing, or whose English changed since its TM entry. */
export function needed(lng, opts = {}) {
  const locales = opts.locales ?? LOCALES;
  const tmPath = path.join(locales, lng, ".tm.json");
  const tm = fs.existsSync(tmPath) ? readJson(tmPath) : {}; // a new locale has no TM yet: everything is needed
  const out = {};
  for (const { ns, flat } of englishFiles(opts)) {
    const target = targetFile(lng, ns);
    const tgt = readTarget(locales, target);
    for (const [k, v] of Object.entries(flat)) {
      if (!(k in tgt) || tm[`${target}::${k}`] !== v) (out[target] ??= {})[k] = v;
    }
  }
  return out;
}

/** Key and placeholder parity of a locale with English, as problem lines. */
export function problems(lng, opts = {}) {
  const locales = opts.locales ?? LOCALES;
  const out = [];
  for (const { ns, flat: en } of englishFiles(opts)) {
    const target = targetFile(lng, ns);
    const tgt = readTarget(locales, target);
    for (const k of Object.keys(en)) {
      if (!(k in tgt)) out.push(`MISSING  ${target} :: ${k}`);
      else if (String(placeholders(en[k])) !== String(placeholders(tgt[k]))) out.push(`PLACEHOLDER MISMATCH  ${target} :: ${k}`);
    }
    for (const k of Object.keys(tgt)) {
      if (/_(zero|one|two|few|many|other)$/.test(k) && k.replace(/_[a-z]+$/, "_other") in en) continue;
      if (!(k in en)) out.push(`EXTRA    ${target} :: ${k}`);
    }
  }
  return out;
}

function nest(flat, order) {
  const root = {};
  for (const key of order) {
    const parts = key.split(".");
    let d = root;
    for (const p of parts.slice(0, -1)) d = d[p] ??= {};
    d[parts[parts.length - 1]] = flat[key];
  }
  return root;
}

/** Merge translations into a locale's catalogs and TM sidecar; returns the refused keys. */
export function merge(lng, translations, opts = {}) {
  const locales = opts.locales ?? LOCALES;
  const english = Object.fromEntries(englishFiles(opts).map(({ ns, flat }) => [targetFile(lng, ns), flat]));
  const tmPath = path.join(locales, lng, ".tm.json");
  const tm = fs.existsSync(tmPath) ? readJson(tmPath) : {}; // a new locale starts its TM here
  const refused = [];
  for (const [target, kv] of Object.entries(translations)) {
    const en = english[target];
    if (!en) throw new Error(`${target} has no English catalog`);
    const existing = readTarget(locales, target);
    for (const [k, v] of Object.entries(kv)) {
      if (!(k in en)) refused.push(`UNKNOWN KEY ${target} :: ${k}`);
      else if (String(placeholders(en[k])) !== String(placeholders(v))) refused.push(`PLACEHOLDER MISMATCH ${target} :: ${k}`);
      else {
        existing[k] = v;
        tm[`${target}::${k}`] = en[k];
      }
    }
    const order = [...Object.keys(en).filter((k) => k in existing), ...Object.keys(existing).filter((k) => !(k in en))];
    const out = path.join(locales, target);
    fs.mkdirSync(path.dirname(out), { recursive: true });
    fs.writeFileSync(out, JSON.stringify(nest(existing, order), null, 2) + "\n");
  }
  const sorted = Object.fromEntries(Object.entries(tm).sort(([a], [b]) => (a < b ? -1 : a > b ? 1 : 0)));
  fs.writeFileSync(tmPath, JSON.stringify(sorted, null, 2) + "\n");
  return refused;
}

if (process.argv[1] && path.resolve(process.argv[1]) === fileURLToPath(import.meta.url)) {
  const [lng, flag] = process.argv.slice(2);
  if (!lng || lng === "en") {
    console.error("usage: locale-diff.mjs <lng> [--validate | --merge <translations.json>]");
    process.exit(2);
  }
  if (flag === "--merge") {
    const refused = merge(lng, readJson(process.argv[4]));
    for (const line of refused) console.error(line);
    console.log(`merged; refused: ${refused.length}`);
    process.exit(refused.length ? 1 : 0);
  } else if (flag === "--validate") {
    const found = problems(lng);
    for (const line of found) console.error(line);
    if (found.length) {
      console.error(`${found.length} problem(s)`);
      process.exit(1);
    }
    console.log("OK: key sets and placeholders match en");
  } else {
    console.log(JSON.stringify(needed(lng), null, 2));
  }
}
