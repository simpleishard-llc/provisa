// Copyright (c) 2026 Kenneth Stott
// Canary: 3c8e1f47-9a2d-4b6e-8f05-d71a2c94e6b3
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

/* eslint-disable react-refresh/only-export-components -- the route list, its test and its provider belong together */

// REQ-2277 (amended 2026-12-16): on the Context pages that describe the business, Provisa's system
// domains (meta, ops, ontology, entities) are not shown. The navbar Domains picker lists no System
// group there, and the domains in view (useViewDomains) leave them out, so their terms, tables and
// counts reach none of those pages' lists, graphs or totals. Entities and Sync are not among them:
// the Entities page's data is the Entities domain's.

import { createContext, useContext, type ReactNode } from "react";
import { useLocation } from "react-router-dom";
import { DomainFilterProvider } from "../context/DomainFilterContext";

/** The routes on which the system domains are not shown. */
export const SYSTEM_DOMAINS_HIDDEN_ROUTES: readonly string[] = [
  "/context/ontology",
  "/context/glossary",
  "/context/health",
  "/context/metrics",
  "/context/tags",
  "/context/classification",
  "/context/search",
  "/context/documents",
];

/** Whether the page at ``pathname`` shows none of the system domains. */
export function hidesSystemDomains(pathname: string): boolean {
  return SYSTEM_DOMAINS_HIDDEN_ROUTES.includes(pathname);
}

const SystemDomainsHiddenContext = createContext(false);

/** Says to everything under it whether the current route hides the system domains. */
export function SystemDomainsHiddenByRoute({ children }: { children: ReactNode }) {
  const { pathname } = useLocation();
  return (
    <SystemDomainsHiddenContext.Provider value={hidesSystemDomains(pathname)}>
      {children}
    </SystemDomainsHiddenContext.Provider>
  );
}

/** The app's domain filter (DomainFilterProvider), with the current route's
 *  SystemDomainsHiddenByRoute inside it. */
export function RouteDomainFilterProvider({ children }: { children: ReactNode }) {
  return (
    <DomainFilterProvider>
      <SystemDomainsHiddenByRoute>{children}</SystemDomainsHiddenByRoute>
    </DomainFilterProvider>
  );
}

/** Whether the page this renders in hides the system domains. */
export function useSystemDomainsHidden(): boolean {
  return useContext(SystemDomainsHiddenContext);
}
