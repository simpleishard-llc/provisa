// Copyright (c) 2026 Kenneth Stott
// Canary: 8a4f1c62-d3e9-47b5-b8a0-6c2e9f17d354
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2252: a relationship's links, one per surface that reads it, each opening that surface's
// Explore editor with the relationship's query, run at once, and each named by its surface. In the
// relationship's detail panel, where they stand under their own heading, each shows its surface's
// name beside its glyph; in a data product's Access section they are drawn as a table's links are
// there, an icon button whose tip names the surface. Both are the shared Query it row (QueryIt).

import { useTranslation } from "react-i18next";
import { QueryItLinks } from "../QueryIt";
import {
  relationshipQueryLinks,
  type RelationshipQueryRef,
  type RelationshipSurfaces,
} from "./relationshipQueries";

export function RelationshipQueryLinks({
  rel,
  name,
  surfaces,
  heading,
  testIdPrefix,
}: {
  rel: RelationshipQueryRef;
  /** What the tips call the relationship: the name the panel shows it by. */
  name: string;
  surfaces: RelationshipSurfaces;
  /** Shown before the links, where they stand on their own (the detail panel). */
  heading?: string;
  testIdPrefix: string;
}) {
  const { t } = useTranslation();
  return (
    <QueryItLinks
      links={relationshipQueryLinks(rel, surfaces, (tool, args) =>
        t("commandQuery.mcpAsk", { tool, args }),
      )}
      labelOf={(surface) => t(`relationshipRow.queryLinks.${surface}`, { name })}
      heading={heading}
      testIdPrefix={testIdPrefix}
    />
  );
}
