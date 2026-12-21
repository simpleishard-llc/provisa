// Copyright (c) 2026 Kenneth Stott
// Canary: 5078103e-be2a-43d4-b539-cf32bc984497
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// Types for locale-diff.mjs, so the vitest guards that import it typecheck under tsc.

/** Flat catalog: dotted key to string. */
export type FlatCatalog = Record<string, string>;

/** Overrides for where the English is read from (tests point these at a temp tree). */
export interface LocaleDiffOptions {
  locales?: string;
  replyEmojiTable?: string;
}

export const LOCALES: string;
export const REPLY_EMOJI_TABLE: string;
export const REPLY_EMOJI_FILE: string;
export const REPLY_EMOJI_PREFIX: string;

export function flatten(obj: object, prefix?: string, out?: FlatCatalog): FlatCatalog;
export function placeholders(s: unknown): string[];
export function englishFiles(opts?: LocaleDiffOptions): { ns: string | null; flat: FlatCatalog }[];
export function targetFile(lng: string, ns: string | null): string;
export function englishByTmKey(lng: string, opts?: LocaleDiffOptions): FlatCatalog;
export function needed(lng: string, opts?: LocaleDiffOptions): Record<string, FlatCatalog>;
export function problems(lng: string, opts?: LocaleDiffOptions): string[];
export function merge(lng: string, translations: Record<string, FlatCatalog>, opts?: LocaleDiffOptions): string[];
