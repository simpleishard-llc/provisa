// Copyright (c) 2026 Kenneth Stott
// Canary: 7378dd48-89f1-486b-a6b1-5348ed9cfc9f
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-1795 (amended 2026-12-17, AVATARS AND EMOJI): who wrote a message, for its avatar.

export type ChatAuthor =
  | { kind: "polly" }
  | { kind: "bot"; name: string }
  | { kind: "person"; name: string | null; picture: string | null };

/** The name a person's initials are taken from: the names they entered, else their sign-in display
 *  name, else the name part of their email; null when none is known (REQ-1795: the default
 *  person avatar, by the amendment's own rule). */
export function personName(who: {
  givenName: string | null;
  familyName: string | null;
  displayName: string | null;
  email: string | null;
}): string | null {
  const entered = [who.givenName, who.familyName].filter((n) => n && n.trim()).join(" ");
  if (entered) return entered;
  if (who.displayName && who.displayName.trim()) return who.displayName.trim();
  if (who.email) return who.email.split("@")[0];
  return null;
}
