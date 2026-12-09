// Copyright (c) 2026 Kenneth Stott
// Canary: eb03db9f-cea2-4abe-8c0a-71a0d2c99d03
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

/**
 * The system domains: those Provisa generates for itself, `meta` (the model's own metadata
 * tables), `ontology` (its glossary definitions) and `ops` (activity traces), and `entities`
 * (REQ-2281: the entity hubs and links, generated; read through ordinary domain rights). They are read like any domain (the Domains menu, a role's domain access, a
 * filter) but no picker offers one as the domain to put something into: a table, view, model,
 * source, data product, command or glossary term.
 *
 * Not `Domain.isSystem`: that also marks the default domain of a single-domain org, which is where
 * everything of that org goes.
 */
export const INTERNAL_DOMAIN_IDS: readonly string[] = ["entities", "meta", "ontology", "ops"];

/**
 * REQ-2141 (amended 2026-12-08): the domains never part of the ontology -- meta, ontology and ops,
 * as provisa/core/domain_policy.py INTERNAL_DOMAIN_IDS. Entities is part of it. The Context pages'
 * Domains picker offers none of these.
 */
export const ONTOLOGY_EXCLUDED_DOMAIN_IDS: readonly string[] = ["meta", "ontology", "ops"];

export function isOntologyExcludedDomain(domainId: string): boolean {
  return ONTOLOGY_EXCLUDED_DOMAIN_IDS.includes(domainId);
}

export function isInternalDomain(domainId: string): boolean {
  return INTERNAL_DOMAIN_IDS.includes(domainId);
}

/** Whether something may be put into `domainId`: not an internal domain, not the unnamed "". */
export function isAssignableDomain(domainId: string): boolean {
  return domainId !== "" && !isInternalDomain(domainId);
}

/** The ids of `domainIds` something may be put into. */
export function assignableDomainIds(domainIds: readonly string[]): string[] {
  return domainIds.filter(isAssignableDomain);
}
