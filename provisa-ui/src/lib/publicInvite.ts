// Copyright (c) 2026 Kenneth Stott
// Canary: 34eed333-8034-422c-9f24-25727cc3c876
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2006: the deployment's public invite ("Use your own data" on provisa.dev) needs no account.
// Followed, it leaves for the page that opens the visitor's sandbox, whatever login the browser
// holds; every other invitation is redeemed by an account (REQ-1616).

import { anonymousFetch } from "./authFetch";
import { controlPlaneOrigin, isOrgSubdomainHost } from "./authHost";
import type { InviteInfo } from "../api/admin";
import { returnTo } from "./crossSubdomainAuth";
import { cameFrom, FROM_PARAM } from "./demoVisit";
import { inviteInAddress } from "./pendingInvite";
import { requestFailed } from "../i18n/serverMessage";

const FOR_PARAM = "for";
const OWN_DATA = "own-data";

/** Whether a sandbox is opened for the visitor's own data, so it opens on the sources page. */
export function opensForOwnData(search: URLSearchParams): boolean {
  return search.get(FOR_PARAM) === OWN_DATA;
}

/** The demo whose sandbox the invitation opens with no account, or null: it is another
 * invitation, or one the server refuses, which the sign-in page says. */
async function demoOpenedBy(token: string): Promise<string | null> {
  const res = await anonymousFetch(`/public/invite-info/${encodeURIComponent(token)}`);
  if (res.status === 404 || res.status === 410) return null;
  if (!res.ok) throw new Error(requestFailed("fetchInviteInfo", res.status));
  return ((await res.json()) as InviteInfo).demo;
}

/**
 * At boot: leave for the visitor's sandbox when the address carries the public invite. Returns
 * whether the page is leaving. The invitation is never written down (pendingInvite), so no account
 * of this browser redeems it later. The sandbox is opened from the control plane's address, as a
 * live demo is: the invited org's own address would ask for a login first.
 */
export async function leaveForPublicSandbox(): Promise<boolean> {
  const token = inviteInAddress();
  if (token === null) return false;
  const demo = await demoOpenedBy(token);
  if (demo === null) return false;
  const origin = isOrgSubdomainHost() ? controlPlaneOrigin() : window.location.origin;
  // The page it leaves for sees only this one before it, so the link goes with it.
  const from = cameFrom(new URLSearchParams(window.location.search));
  const params = new URLSearchParams({ [FOR_PARAM]: OWN_DATA, [FROM_PARAM]: from });
  returnTo(`${origin}/demos/${encodeURIComponent(demo)}?${params}`);
  return true;
}
