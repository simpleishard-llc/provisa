// Copyright (c) 2026 Kenneth Stott
// Canary: 04b366e7-9aed-42c9-bce7-7feee58909d6
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// The one Query it row (REQ-2277, amended 2026-12-19; REQ-2252, REQ-1159, REQ-1319): an object's
// links, one per surface that reads it (SQL, GraphQL, Cypher, SPARQL and the rest), for a table, a
// relationship, a metric and a command alike. Under their "Query it" heading each link shows its
// surface's name beside its glyph, or the words its place gives it (the GraphQL page's "See it in
// gRPC"); with neither (a data product's Access section) each is an icon button whose tip names the
// surface. The row never wraps: the links that fit stay on it and the rest go into a (...) menu at
// its end (OverflowRow, the page header's overflow), where each is named. queryItGuard fails a file
// that draws query links without it.

import type { ReactNode } from "react";
import { useTranslation } from "react-i18next";
import { useNavigate } from "react-router-dom";
import { ActionIcon, Button, Text } from "@mantine/core";
import { OverflowRow } from "./OverflowRow";
import { Tip } from "./Tip";
import { usePageOpen } from "../hooks/usePageOpen";
import { GLYPH } from "./relationships/queryGlyphs";
import type {
  QueryLink,
  QuerySurface,
  RelationshipSurface,
} from "./relationships/relationshipQueries";

/** One query link: an icon button with its tip, as the Access section draws each. */
export function QueryLinkIcon({
  label,
  testId,
  onClick,
  children,
}: {
  label: string;
  testId: string;
  onClick: () => void;
  children: ReactNode;
}) {
  return (
    <Tip text={label} named>
      <ActionIcon
        variant="subtle"
        size="sm"
        aria-label={label}
        data-testid={testId}
        onClick={onClick}
      >
        {children}
      </ActionIcon>
    </Tip>
  );
}

/** One query link named by its surface: its glyph and the surface's name, with its tip. */
function QueryLinkButton({
  label,
  text,
  testId,
  onClick,
  glyph,
}: {
  label: string;
  text: string;
  testId: string;
  onClick: () => void;
  glyph: ReactNode;
}) {
  return (
    <Tip text={label} named>
      <Button
        variant="subtle"
        size="compact-xs"
        leftSection={glyph}
        aria-label={label}
        data-testid={testId}
        onClick={onClick}
        style={{ flexShrink: 0 }}
      >
        {text}
      </Button>
    </Tip>
  );
}

/** The page each surface's link opens. */
const SURFACE_PAGE: Record<QuerySurface, string> = {
  cypher: "/graph",
  sql: "/sql",
  sparql: "/sparql",
  graphql: "/query",
  rest: "/openapi",
  grpc: "/grpc",
  jsonapi: "/jsonapi",
  odata: "/odata",
  mcp: "/explore",
};

/** An object's Query it row: one link per surface whose page the person may open (REQ-2469),
 * ``onChoose`` called with the one chosen. */
export function QueryIt<S extends QuerySurface>({
  surfaces,
  onChoose,
  labelOf,
  textOf,
  heading,
  testIdPrefix,
}: {
  surfaces: readonly S[];
  onChoose: (surface: S) => void;
  /** Each link's tip: what it reads, on which surface. */
  labelOf: (surface: S) => string;
  /** Each link's own words, where they are not its surface's name ("See it in gRPC"). */
  textOf?: (surface: S) => string;
  /** Shown before the links, where they stand on their own. */
  heading?: string;
  testIdPrefix: string;
}) {
  const { t } = useTranslation();
  const pageOpen = usePageOpen();
  const open = surfaces.filter((surface) => pageOpen(SURFACE_PAGE[surface]));
  if (open.length === 0) return null;
  const headed = heading !== undefined;
  const named = headed || textOf !== undefined;
  const items = open.map((surface) => {
    const label = labelOf(surface);
    const testId = `${testIdPrefix}-query-${surface}`;
    const choose = () => onChoose(surface);
    const button = (
      <QueryLinkButton
        label={label}
        text={textOf ? textOf(surface) : t(`relationshipRow.queryLinks.surfaces.${surface}`)}
        testId={testId}
        onClick={choose}
        glyph={GLYPH[surface]}
      />
    );
    return {
      key: surface,
      row: named ? (
        button
      ) : (
        <QueryLinkIcon label={label} testId={testId} onClick={choose}>
          {GLYPH[surface]}
        </QueryLinkIcon>
      ),
      // In the menu every link is named by its surface: a bare glyph there says nothing.
      menu: button,
    };
  });
  return (
    <OverflowRow
      items={items}
      measure="row"
      lead={
        headed && (
          <Text component="span" fz="sm" c="dimmed" mr={4} style={{ flexShrink: 0 }}>
            {heading}
          </Text>
        )
      }
      className="query-it-row"
      // One line that fills the room it is given, never wider: what does not fit goes to the (...).
      style={{
        display: "flex",
        flexWrap: "nowrap",
        alignItems: "center",
        gap: 4,
        flex: "1 1 0",
        minWidth: 0,
        marginBottom: headed ? "var(--mantine-spacing-md)" : 0,
      }}
      testId={`${testIdPrefix}-query-links`}
      moreTestId={`${testIdPrefix}-query-more`}
      menuTestId={`${testIdPrefix}-query-menu`}
    />
  );
}

/** A Query it row of ready links, each opening its Explore editor with its query. */
export function QueryItLinks({
  links,
  labelOf,
  textOf,
  heading,
  testIdPrefix,
}: {
  links: { surface: RelationshipSurface; link: QueryLink }[];
  /** Each link's tip: what it reads, on which surface. */
  labelOf: (surface: RelationshipSurface) => string;
  /** Each link's own words, where they are not its surface's name. */
  textOf?: (surface: RelationshipSurface) => string;
  /** Shown before the links, where they stand on their own. */
  heading?: string;
  testIdPrefix: string;
}) {
  const navigate = useNavigate();
  const linkOf = new Map(links.map(({ surface, link }) => [surface, link]));
  return (
    <QueryIt
      surfaces={links.map(({ surface }) => surface)}
      onChoose={(surface) => {
        const link = linkOf.get(surface);
        if (link) navigate(link.to, { state: link.state });
      }}
      labelOf={labelOf}
      textOf={textOf}
      heading={heading}
      testIdPrefix={testIdPrefix}
    />
  );
}
