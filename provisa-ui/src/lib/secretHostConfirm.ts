// Copyright (c) 2026 Kenneth Stott
// Canary: 500f10d5-6405-47de-999b-9b887a235092
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2457 rule 4: a secret entered for one host is not used for another until the user confirms it,
// in a question that names both. The server refuses the save and says which secret and which hosts
// (`secrets.other_host`); the question is drawn here from that refusal, never from Polly's words, and
// the save is sent once more with what the user agreed to in a header. Polly's tools set no header.

import { Kind, visit, type DocumentNode, type FieldNode } from "graphql";

export const HOSTS_CONFIRMED_HEADER = "x-provisa-secret-hosts-confirmed";
const CODE = "secrets.other_host";
const SAVES = new Set(["createSource", "updateSource"]);

export interface OtherHostUse {
  name: string;
  saved_for: string[];
  used_for: string[];
}

/** REQ-2457: the source whose code a destination is (a code source's secrets go to its code, not
 *  to a host), or null for a host. The server names it `code:<source>@<digest>`. */
export function codeSourceOf(destination: string): string | null {
  const found = /^code:(.+)@[0-9a-f]{64}$/.exec(destination);
  return found ? found[1] : null;
}

/** Each destination as the person reads it: a host as written, a code source's code in words. */
export function shownDestinations(
  destinations: string[],
  codeOf: (source: string) => string,
): string {
  return destinations
    .map((d) => {
      const source = codeSourceOf(d);
      return source === null ? d : codeOf(source);
    })
    .join(", ");
}

type Asker = (uses: OtherHostUse[]) => Promise<boolean>;
let asker: Asker | null = null;

/** The dialog that puts the question (SecretHostConfirm), mounted once in the app's shell. */
export function setHostAsker(ask: Asker): () => void {
  asker = ask;
  return () => {
    if (asker === ask) asker = null;
  };
}

/** The uses a refused save has to have confirmed, or null when it was not refused for that. */
export function refusedUses(answer: unknown): OtherHostUse[] | null {
  const said = answer as { code?: unknown; params?: { uses?: OtherHostUse[] } | null } | null;
  return said?.code === CODE && said.params?.uses ? said.params.uses : null;
}

/** The header that carries the user's yes, or null when they said no. A save sent where no dialog
 *  is mounted is not confirmed: the server's refusal stands. */
export async function confirmHosts(uses: OtherHostUse[]): Promise<Record<string, string> | null> {
  if (asker === null || !(await asker(uses))) return null;
  const pairs = uses.flatMap((use) => use.used_for.map((host) => [use.name, host]));
  return { [HOSTS_CONFIRMED_HEADER]: encodeURIComponent(JSON.stringify(pairs)) };
}

/** One request, asked about and sent again when what it saves would send a secret to a host it was
 *  not saved for, once for each question the server puts (a spec it reads on the way may name a
 *  further host). A no returns the refusal. `send` makes the request, with the headers of the yes.
 *  Every request of the app goes through it (installAuthFetch), so no save has to ask for itself. */
export async function confirmingHosts(
  send: (agreed: Record<string, string>) => Promise<Response>,
): Promise<Response> {
  let res = await send({});
  while (res.status === 409) {
    const uses = refusedUses(
      await res
        .clone()
        .json()
        .catch(() => null),
    );
    const agreed = uses && (await confirmHosts(uses));
    if (!agreed) return res;
    res = await send(agreed);
  }
  return res;
}

/** `query` asking its source save for the refusal's code and hosts, which a mutation Polly wrote may
 *  leave out; null when it is not one source save. One that does anything else as well is not sent
 *  twice. */
export function asksForHosts(query: DocumentNode): DocumentNode | null {
  const operations = query.definitions.filter((d) => d.kind === Kind.OPERATION_DEFINITION);
  const roots = operations.flatMap((o) => o.selectionSet.selections);
  const root = roots[0];
  if (roots.length !== 1 || root.kind !== Kind.FIELD || !SAVES.has(root.name.value)) return null;
  const field = (name: string): FieldNode => ({
    kind: Kind.FIELD,
    name: { kind: Kind.NAME, value: name },
  });
  return visit(query, {
    Field: (node) =>
      node === root && node.selectionSet
        ? {
            ...node,
            selectionSet: {
              ...node.selectionSet,
              selections: [...node.selectionSet.selections, field("code"), field("params")],
            },
          }
        : undefined,
  });
}
