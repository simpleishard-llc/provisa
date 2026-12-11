// Copyright (c) 2026 Kenneth Stott
// Canary: bc9e1407-8691-4faa-a643-6eeb8fb964be
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

/** The depths a focus can be read to, in steps between terms; Infinity is All, the connected part
 * to its end (REQ-2174, amended 2026-11-12). */
export const DEPTHS = [1, 2, 3, 4, Infinity];

/** A depth as the control and the remembered scope hold it: All as "all". */
export const depthValue = (d: number) => (d === Infinity ? "all" : String(d));
export const depthOf = (v: string) => (v === "all" ? Infinity : Number(v));
