// Copyright (c) 2026 Kenneth Stott
// Canary: 689c6dd8-e9fc-41e5-b431-c853ed6e172d
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2006: a demo sandbox that is over says so. Its address opened in a tab that does not hold its
// visit, or a visit whose sandbox has ended, shows a page offering the demo again, never a sign-in.
// Which demo it was is the server's answer (fetchSandboxAddress), read from its own record of the
// sandbox: nothing in the address or the browser names it.

import { fetchSandboxAddress, isDemoSandbox } from "../api/demoSandbox";
import { controlPlaneOrigin, isOrgSubdomainHost, orgFromHost } from "./authHost";
import { getStored, visitorActive } from "./browserStorage";
import { returnTo } from "./crossSubdomainAuth";
import { clearSessionState } from "./session";

/** The org of this tab's visit, null when it is no visit: its address names it, or on a host that
 * addresses no org by name (`localhost`) what the visit was opened with. */
export function visitedOrg(): string | null {
  if (!visitorActive()) return null;
  return isOrgSubdomainHost() ? orgFromHost() : getStored("provisa_org", { global: true });
}

/** The demo of the visit to `org` whose token the server has refused; null when the server knows no
 * visitor's sandbox by it. */
export async function demoOfRefusedVisit(org: string | null): Promise<string | null> {
  return org === null ? null : (await fetchSandboxAddress(org)).demo;
}

/**
 * At boot, before any login is read or asked for: the demo to offer again, or null when the page is
 * to start as it does. A visit is over once its sandbox has ended. With no visit, a visitor's
 * sandbox is never this tab's to open, ended or not. A person's own ("Try it Out") sandbox and every
 * other org's address are null.
 */
export async function demoToOpenAgain(): Promise<string | null> {
  if (visitorActive()) {
    const org = visitedOrg();
    if (org === null) return null;
    const { demo, ended } = await fetchSandboxAddress(org);
    return ended ? demo : null;
  }
  if (!isOrgSubdomainHost() || !isDemoSandbox(orgFromHost())) return null;
  return (await fetchSandboxAddress(orgFromHost())).demo;
}

/** Leave for a new sandbox of `demo`, opened on the control plane's address as any live demo is.
 * The visit that is over ends; a login the browser holds is left as it is. */
export function openDemoAgain(demo: string): void {
  if (visitorActive()) clearSessionState();
  const origin = isOrgSubdomainHost() ? controlPlaneOrigin() : window.location.origin;
  returnTo(`${origin}/demos/${encodeURIComponent(demo)}`);
}
