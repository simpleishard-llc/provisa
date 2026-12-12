// Copyright (c) 2026 Kenneth Stott
// Canary: 9b49081f-7932-46bc-8256-55d7af6d42fa
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

import type { MouseEvent, ReactNode } from "react";
import { Link } from "react-router-dom";
import { Anchor } from "@mantine/core";
import { useAuth } from "../context/AuthContext";
import { entityLink, pageLink, type EntityKind } from "../lib/entityHref";

/** REQ-2259: a link to another page's thing, drawn only when the viewer holds that page's right;
 * otherwise its name as plain text. REQ-2277 rule 6: every name of an object the UI shows is drawn
 * through it (objectLinkGuard). A link in a list row opens its object, not the row's: the press
 * stops at the link. */
export function EntityLink({
  kind,
  id,
  table,
  section,
  children,
  testId,
}: {
  kind: EntityKind;
  id: string | number;
  table?: number;
  /** A library section's mark (sectionMark), for kind ``section``. */
  section?: string | null;
  children: ReactNode;
  testId?: string;
}) {
  const { capabilities } = useAuth();
  const href = entityLink(capabilities, kind, id, table, section);
  if (href === undefined) return <span data-testid={testId}>{children}</span>;
  return (
    <Anchor component={Link} to={href} inherit data-testid={testId} onClick={stopAtLink}>
      {children}
    </Anchor>
  );
}

const stopAtLink = (e: MouseEvent) => e.stopPropagation();

/** REQ-2259: a link to a page (or a page narrowed by its query), drawn only when the viewer holds
 * that page's right; otherwise its words as plain text. */
export function EntityPageLink({
  href,
  inherit,
  children,
  testId,
}: {
  href: string;
  /** Drawn in the text around it, as in a list's cell. */
  inherit?: boolean;
  children: ReactNode;
  testId?: string;
}) {
  const { capabilities } = useAuth();
  const to = pageLink(capabilities, href);
  if (to === undefined) return <span data-testid={testId}>{children}</span>;
  return (
    <Anchor component={Link} to={to} inherit={inherit} data-testid={testId} onClick={stopAtLink}>
      {children}
    </Anchor>
  );
}
