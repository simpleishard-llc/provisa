// Copyright (c) 2026 Kenneth Stott
// Canary: d41148a7-acc9-4c7d-ae34-dbea8b6230bb
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2468: a request to Provisa as the person signed in to the application. The application's own
// function gives their token; there is no shared key, and nothing is sent without one.

/** Gives the token of the person signed in to the application, from an identity provider Provisa
 *  trusts; null when nobody is. It is called for every request, so it answers with the token it
 *  holds. `refused`: the last one was missing or expired, and a new one is needed. */
export type GetToken = (asked: { refused: boolean }) => Promise<string | null>;

export interface ProvisaAddress {
  /** Where Provisa is: https://data.example.com */
  url: string;
  getToken: GetToken;
  /** The organization, where the address does not say it. */
  organization?: string;
  /** The environment; left out, prod. */
  environment?: string;
}

/** Nobody is signed in: the application gave no token, or Provisa took none it gave. */
export class SignInNeeded extends Error {}

/** The token is another person's than the one the conversation was begun with. */
export class PersonChanged extends Error {}

export interface Asking {
  /** `address` is read as each request is sent, not when it is asked for. */
  request: (address: () => ProvisaAddress, path: string, init: RequestInit) => Promise<Response>;
}

/** Requests to Provisa, told of by `onSignedIn(false)` while a new token is waited for and
 *  `onSignedIn(true)` once Provisa took it; each as the person whose token it is then. Before a new token carries
 *  anything, Provisa is asked whose it is: what one person was answered is never sent as another. */
export function asking(onSignedIn: (signedIn: boolean) => void): Asking {
  let known: { token: string; person: string } | null = null;

  const send = (at: ProvisaAddress, path: string, init: RequestInit, token: string) => {
    const { url, organization, environment } = at;
    return fetch(`${url.replace(/\/+$/, "")}${path}`, {
      ...init,
      credentials: "omit",
      headers: {
        ...init.headers,
        Authorization: `Bearer ${token}`,
        ...(organization !== undefined && { "X-Org-Provisa": organization }),
        ...(environment !== undefined && { "X-Provisa-Env": environment }),
      },
    });
  };

  /** Whether Provisa takes `token`; PersonChanged when it is another person's. */
  const taken = async (
    at: ProvisaAddress,
    token: string,
    signal: AbortSignal | null | undefined,
  ) => {
    if (known?.token === token) return true;
    const answer = await send(at, "/auth/me", { signal }, token);
    if (answer.status === 401) return false;
    if (!answer.ok) throw new Error(await refusalOf(answer));
    const { user_id: person } = (await answer.json()) as { user_id: string };
    const before = known;
    known = { token, person };
    if (before !== null && before.person !== person) {
      throw new PersonChanged();
    }
    return true;
  };

  return {
    request: async (address, path, init) => {
      for (const refused of [false, true]) {
        if (refused) onSignedIn(false);
        const token = await address().getToken({ refused });
        if (!token || !(await taken(address(), token, init.signal))) continue;
        const answer = await send(address(), path, init, token);
        if (answer.status === 401) continue;
        onSignedIn(true);
        return answer;
      }
      throw new SignInNeeded();
    },
  };
}

/** A refusal as the server says it. */
export async function refusalOf(answer: Response): Promise<string> {
  const said: unknown = answer.headers.get("content-type")?.includes("application/json")
    ? ((await answer.json()) as { detail?: unknown }).detail
    : undefined;
  return typeof said === "string" ? said : `${answer.status} ${answer.statusText}`;
}

/** Where `link`, as Provisa gave it, is on the Provisa at `url`; null when it is served elsewhere,
 *  as a file in an object store is, by an address that needs no token. */
export function pathOn(url: string, link: string): string | null {
  const base = url.replace(/\/+$/, "");
  const at = new URL(link, `${base}/`).href;
  return at.startsWith(`${base}/`) ? at.slice(base.length) : null;
}
