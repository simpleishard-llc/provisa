// Copyright (c) 2026 Kenneth Stott
// Canary: 2a7d5e91-6c38-4f1b-9e04-b8c3d1f6a257
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2432: the browser keys Polly hints keep (context/pollyHints.ts), in a module of their own so
// lib/session can clear the session's ones at sign-out without importing the hints themselves.

/** The user setting that turns every Polly hint off: the person's preference, kept for the browser. */
export const POLLY_HINTS_OFF_KEY = "provisa.pollyHints.off";
/** The hints shown this session ("at most once per session"). */
export const POLLY_HINTS_SHOWN_KEY = "provisa.pollyHints.shown";
/** The questions asked on Ask this session, for the asked-again hint. */
export const POLLY_HINTS_ASKED_KEY = "provisa.pollyHints.asked";

/** Kept in this tab's sessionStorage, and gone with the session at sign-out. */
export const POLLY_HINT_SESSION_KEYS = [POLLY_HINTS_SHOWN_KEY, POLLY_HINTS_ASKED_KEY] as const;
