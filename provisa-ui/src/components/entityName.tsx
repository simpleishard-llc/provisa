// Copyright (c) 2026 Kenneth Stott
// Canary: ec8b2492-d65c-4fd8-a9be-cda2d2ba4a72
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

import { Fragment, type ReactNode } from "react";
import type { EntityKind } from "../lib/entityHref";
import { EntityLink } from "./EntityLink";

/**
 * REQ-2277 rule 6: the object `kind` `id` named by its id, as its link; null where none is set, so a
 * detail field shows its one empty mark (DetailFields) and a list cell its own.
 */
export function entityName(
  kind: EntityKind,
  id: string | null | undefined,
  testId?: string,
): ReactNode {
  if (id === null || id === undefined || id === "") return null;
  return (
    <EntityLink kind={kind} id={id} testId={testId}>
      {id}
    </EntityLink>
  );
}

/** Names on one line of text, comma-separated. */
export function commaSeparated(names: readonly ReactNode[]): ReactNode {
  return names.map((name, i) => (
    <Fragment key={i}>
      {i > 0 && ", "}
      {name}
    </Fragment>
  ));
}

/** The grant and scope lists' mark for every domain, which is no domain's id. */
const EVERY_DOMAIN = "*";

/** The domains `ids` on one line, each its link; null where there are none. */
export function domainNames(ids: readonly string[]): ReactNode {
  if (ids.length === 0) return null;
  return commaSeparated(ids.map((id) => (id === EVERY_DOMAIN ? id : entityName("domain", id))));
}
