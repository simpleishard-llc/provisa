// Copyright (c) 2026 Kenneth Stott
// Canary: 48650ebd-6c7f-4190-af45-4e6681f5d558
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2130: a term's role in the ontology, by what grounds it: Class (tables), Property (columns),
// Concept (neither). Its tip says what the role means.

import { useTranslation } from "react-i18next";
import { Badge, Group } from "@mantine/core";
import { Box, Eye, Lightbulb, Tag, type LucideIcon } from "lucide-react";
import {
  termRole,
  type GlossaryTermSummary,
  type TermGrounding,
  type TermRole,
  type TermStatus,
} from "../../api/glossary";
import { Tip } from "../Tip";
import { GroundIcon } from "../GroundIcon";
import { toReview } from "./termFindings";
import { StatusBadge } from "../StatusBadge";
import { LIFECYCLE_TONE } from "../lifecycle/lifecycleTone";
import { TermRoleCard } from "./TermRoleCard";

const COLOUR: Record<TermRole, string> = { class: "grape", property: "blue", concept: "gray" };

const ROLE_ICON: Record<TermRole, LucideIcon> = { class: Box, property: Tag, concept: Lightbulb };
const ICON_SIZE = 16;

/** A chip drawn as an icon: the word is its accessible name and its tip, so the list gives the
 * term name the room the word took. */
function IconChip({
  icon: Icon,
  colour,
  word,
  help,
  testId,
  data,
}: {
  icon: LucideIcon;
  colour: string;
  word: string;
  help?: string;
  testId?: string;
  data?: Record<string, string | boolean | undefined>;
}) {
  return (
    <Tip text={help ? `${word}: ${help}` : word} named>
      <span
        role="img"
        aria-label={word}
        data-testid={testId}
        style={{
          display: "inline-flex",
          alignItems: "center",
          color: `var(--mantine-color-${colour}-6)`,
        }}
        {...data}
      >
        <Icon size={ICON_SIZE} aria-hidden />
      </span>
    </Tip>
  );
}

/** A term's status, set by people (REQ-1387, REQ-2144); a draft says what approval changes. */
export function TermStatusBadge({
  status,
  testId,
  draftHelp,
}: {
  status: TermStatus;
  testId?: string;
  /** What a draft's tip says in place of the general draft help (the term's panel: which test it
   * still fails). */
  draftHelp?: string;
}) {
  const { t } = useTranslation();
  return (
    <StatusBadge
      status={status}
      tone={LIFECYCLE_TONE[status]}
      label={t(`glossaryTab.status_${status}`)}
      help={status === "draft" ? (draftHelp ?? t("glossaryTab.draftHelp")) : undefined}
      testId={testId}
    />
  );
}

/** A term's grounding, computed (REQ-1387): the ground symbol, green when it reaches data through
 * approved terms, muted when only through terms not yet approved; nothing when it reaches no data.
 * Its tip and accessible name say how far it reaches. */
export function TermGroundingChip({
  grounding,
  columns = 0,
  tables = 0,
  testId,
}: {
  grounding: TermGrounding;
  /** The columns the term names. */
  columns?: number;
  /** The tables the term names. */
  tables?: number;
  testId?: string;
}) {
  const { t } = useTranslation();
  if (grounding === "not_grounded") return null;
  const pending = grounding === "grounded_pending";
  const help = pending
    ? t("glossaryTab.groundingPendingHelp")
    : columns > 0
      ? t("glossaryTab.groundingReachColumns", { count: columns })
      : tables > 0
        ? t("glossaryTab.groundingReachTables", { count: tables })
        : t("glossaryTab.groundingGroundedHelp");
  return (
    <Tip text={help} named>
      <span
        style={{ display: "inline-flex", alignItems: "center" }}
        data-testid={testId}
        data-grounding={grounding}
      >
        <GroundIcon state={grounding} size={16} label={help} />
      </span>
    </Tip>
  );
}

export function TermRoleBadge({
  term,
  role: given,
  dangling = false,
  testId,
  iconOnly = false,
}: {
  /** The term, its role read from what grounds it; or the role itself, where the server gave it. */
  term?: { table_count: number; ref_count: number };
  role?: TermRole;
  /** The role as its icon alone; the word is its name and tip (the term list). */
  iconOnly?: boolean;
  /** A concept connected to no term that names data: said in red. */
  dangling?: boolean;
  testId?: string;
}) {
  const { t } = useTranslation();
  const role = given ?? (term ? termRole(term) : null);
  if (role === null) throw new Error("TermRoleBadge: a term or a role is given");
  if (iconOnly)
    return (
      <IconChip
        icon={ROLE_ICON[role]}
        colour={dangling ? "red" : COLOUR[role]}
        word={t(`glossaryTab.role_${role}`)}
        help={dangling ? t("glossaryTab.danglingHelp") : t(`glossaryTab.roleHelp_${role}`)}
        testId={testId}
        data={{ "data-role": role, "data-dangling": dangling || undefined }}
      />
    );
  return (
    <Tip text={dangling ? t("glossaryTab.danglingHelp") : t(`glossaryTab.roleHelp_${role}`)}>
      <Badge
        size="xs"
        variant="light"
        color={dangling ? "red" : COLOUR[role]}
        data-testid={testId}
        data-role={role}
        data-dangling={dangling || undefined}
      >
        {t(`glossaryTab.role_${role}`)}
      </Badge>
    </Tip>
  );
}

/** The icon of a term's kind (Class, Property, Concept) before its name in the term list. A Class's
 * and a Property's opens the card of its Properties and Classes (REQ-2141); a Concept has neither,
 * so its icon has its tip alone. */
export function TermKindIcon({ term }: { term: GlossaryTermSummary }) {
  const role = termRole(term);
  if (role !== "concept")
    return (
      <TermRoleCard
        termId={term.id}
        role={role}
        icon={ROLE_ICON[role]}
        colour={COLOUR[role]}
        testId={`glossary-role-${term.id}`}
      />
    );
  return (
    <TermRoleBadge
      term={term}
      dangling={term.grounding === "not_grounded"}
      iconOnly
      testId={`glossary-role-${term.id}`}
    />
  );
}

/** A term's marks after its name in the term list: To review, then, where the list has narrowed to
 * the names beside an open term (REQ-2277, amended 2026-12-23), what its columns say otherwise --
 * its status when deprecated or retired and its grounding (a Concept only). */
export function TermListBadges({
  term,
  columns = false,
}: {
  term: GlossaryTermSummary;
  /** The list shows its status and grounding columns, so the row's marks do not repeat them. */
  columns?: boolean;
}) {
  const { t } = useTranslation();
  return (
    <Group gap={4} wrap="nowrap">
      {/* What it needs looked at is in its panel's To review section; the list marks it only. */}
      {toReview(term) && (
        <IconChip
          icon={Eye}
          colour="orange"
          word={t("glossaryTab.toReview")}
          testId={`glossary-review-${term.id}`}
        />
      )}
      {/* REQ-1387 (amended 2026-12-07, COVERAGE STATES): draft status is shown only where it is
          sought -- the counts, the To review filter, the Status column and the term's own Status
          line -- so the marks carry no Draft; a deprecated or retired term keeps its word. */}
      {!columns && (term.status === "deprecated" || term.status === "retired") && (
        <TermStatusBadge status={term.status} testId={`glossary-status-${term.id}`} />
      )}
      {/* A Class or Property is bound to a table or column, so it is always grounded and the symbol
          would repeat its role: only a Concept shows it. */}
      {!columns && termRole(term) === "concept" && (
        <TermGroundingChip
          grounding={term.grounding}
          columns={term.ref_count}
          tables={term.table_count}
          testId={`glossary-grounding-${term.id}`}
        />
      )}
    </Group>
  );
}
