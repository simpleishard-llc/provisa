// Copyright (c) 2026 Kenneth Stott
// Canary: 9d2e4b71-0c5f-4a38-b6e2-7f1a3c8d5e90
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2365: a column restriction's cell, the one used wherever a list shows a column's or command's
// role list (visible_to), under the label Restricted to. It shows the topmost roles the restriction
// admits, each as a chip: a role the list names whose parent the list also admits (named, or below a
// named role: security/inheritance.py) is not a chip of its own but sits under that parent. A
// composite entry names no single role and is its own chip. A chip whose role has descendants
// carries a +N button (N the roles admitted through it) that expands, in place and indented, to the
// roles inheriting directly from it, each with its own +N when it has descendants; collapsed by
// default. The cell is at most three chip rows tall and scrolls inside itself beyond that. The list
// is an allow-list: one that admits only the readers the org's default read roles admit (every role
// it names a default role or below one, and every default role admitted) shows nothing, any other
// shows its roles, and an empty one admits no role and says so.

import { Fragment, useState } from "react";
import { useTranslation } from "react-i18next";
import { Badge, Group, Text } from "@mantine/core";
import { grantLabel, grantParts } from "../lib/grants";
import { EntityLink } from "./EntityLink";
import { Tip } from "./Tip";
import {
  admitsOnlyTheDefault,
  entrySuccessors,
  inheritingRoles,
  topmostEntries,
  type RoleNode,
} from "./restrictedToRoles";
import { useDefaultReadRoles } from "../hooks/useDefaultReadRoles";

/** The gap between chips, across and down. */
const CHIP_GAP = 4;
/** A size-sm chip's height: Mantine's Badge sets it on the badge itself (its --badge-height-sm is
 *  scoped to the badge), so the cell, which holds the badges, names the same value. */
const CHIP_HEIGHT = "1.125rem * var(--mantine-scale)";
/** Three rows of chips and the two gaps between them: the cell's height at most. */
export const RESTRICTED_CELL_MAX_HEIGHT = `calc(3 * ${CHIP_HEIGHT} + ${2 * CHIP_GAP}px)`;

const chipStyle = { textTransform: "none" as const };

/** REQ-2277 rule 6: an entry's roles, each a link to its role; a composite's joined by "and". */
export function EntryRoles({ entry }: { entry: string }) {
  const { t } = useTranslation();
  return grantParts(entry).map((role, i) => (
    <Fragment key={role}>
      {i > 0 && ` ${t("grantPicker.and")} `}
      <EntityLink kind="role" id={role}>
        {role}
      </EntityLink>
    </Fragment>
  ));
}

/** The +N button that opens a chip's successors: a badge drawn as a button, so it is a chip row's
 *  height and the cap stays three rows. */
function MoreButton({
  count,
  label,
  open,
  onToggle,
  testId,
}: {
  count: number;
  label: string;
  open: boolean;
  onToggle: () => void;
  testId: string;
}) {
  const { t } = useTranslation();
  return (
    <Badge
      component="button"
      type="button"
      size="sm"
      variant="transparent"
      color="gray"
      style={{ cursor: "pointer" }}
      aria-expanded={open}
      aria-label={t(open ? "restrictedToCell.hideInheriting" : "restrictedToCell.showInheriting", {
        count,
        role: label,
      })}
      data-testid={testId}
      // The cell sits in a list row whose click opens the row: the button only expands.
      onClick={(e) => {
        e.stopPropagation();
        onToggle();
      }}
    >
      {`+${count}`}
    </Badge>
  );
}

/** An open chip's successors, in place after it and indented by a rule on their left, so a nested
 *  expansion reads as a level below its parent. */
function Successors({
  path,
  parentLabel,
  successors,
  roles,
  testId,
}: {
  path: string;
  parentLabel: string;
  successors: readonly string[];
  roles: readonly RoleNode[];
  testId: string;
}) {
  return (
    <Group
      gap={CHIP_GAP}
      wrap="wrap"
      data-testid={`${testId}-successors-${path}`}
      style={{
        borderLeft: "2px solid var(--mantine-color-default-border)",
        paddingLeft: CHIP_GAP,
      }}
    >
      {successors.map((role) => (
        <InheritedChip
          key={role}
          role={role}
          parentPath={path}
          parentLabel={parentLabel}
          roles={roles}
          testId={testId}
        />
      ))}
    </Group>
  );
}

/** A role admitted by inheritance, under the chip it inherits from; its own +N opens its children. */
function InheritedChip({
  role,
  parentPath,
  parentLabel,
  roles,
  testId,
}: {
  role: string;
  parentPath: string;
  parentLabel: string;
  roles: readonly RoleNode[];
  testId: string;
}) {
  const { t } = useTranslation();
  const [open, setOpen] = useState(false);
  const path = `${parentPath}/${role}`;
  const inheriting = inheritingRoles(role, roles);
  return (
    <>
      <Tip text={t("restrictedToCell.inheritsFrom", { role: parentLabel })}>
        <Badge
          size="sm"
          variant="outline"
          color="gray"
          ff="monospace"
          style={{ ...chipStyle, opacity: 0.75 }}
          data-testid={`${testId}-inherited-${parentPath}-${role}`}
        >
          <EntityLink kind="role" id={role}>
            {role}
          </EntityLink>
        </Badge>
      </Tip>
      {inheriting.length > 0 && (
        <MoreButton
          count={inheriting.length}
          label={role}
          open={open}
          onToggle={() => setOpen(!open)}
          testId={`${testId}-more-${path}`}
        />
      )}
      {open && (
        <Successors
          path={path}
          parentLabel={role}
          successors={entrySuccessors(role, roles)}
          roles={roles}
          testId={testId}
        />
      )}
    </>
  );
}

/** A topmost entry's chip: a role the list names with no admitted parent, or a composite entry. */
function RoleChip({
  entry,
  roles,
  testId,
}: {
  entry: string;
  roles: readonly RoleNode[];
  testId: string;
}) {
  const { t } = useTranslation();
  const [open, setOpen] = useState(false);
  const label = grantLabel(entry, t);
  const inheriting = inheritingRoles(entry, roles);
  return (
    <>
      <Badge
        size="sm"
        variant="light"
        ff="monospace"
        style={chipStyle}
        data-testid={`${testId}-chip-${entry}`}
      >
        <EntryRoles entry={entry} />
      </Badge>
      {inheriting.length > 0 && (
        <MoreButton
          count={inheriting.length}
          label={label}
          open={open}
          onToggle={() => setOpen(!open)}
          testId={`${testId}-more-${entry}`}
        />
      )}
      {open && (
        <Successors
          path={entry}
          parentLabel={label}
          successors={entrySuccessors(entry, roles)}
          roles={roles}
          testId={testId}
        />
      )}
    </>
  );
}

/**
 * A role list's cell (REQ-2365). A list admitting only the default read roles' readers shows nothing; an
 * empty list admits no role and says "No role"; any other list shows its topmost admitted roles. Nothing is shown
 * until the default read roles are read. A null list is not this cell's to show (the caller says it
 * is withheld). `roles` is the roles list the page loaded, their parents placing each under the
 * roles it inherits from.
 */
export function RestrictedToCell({
  entries,
  roles,
  testId = "restricted-to",
  showDefault = false,
}: {
  entries: readonly string[];
  roles: readonly RoleNode[];
  testId?: string;
  /** A list admitting only the default read roles' readers is shown too: a field that answers who
   *  may use a thing, where nothing shown would read as nobody. */
  showDefault?: boolean;
}) {
  const { t } = useTranslation();
  const defaults = useDefaultReadRoles();
  if (entries.length === 0) {
    return (
      <Text span size="sm" c="dimmed" data-testid={`${testId}-no-role`}>
        {t("restrictedToCell.noRole")}
      </Text>
    );
  }
  if (!showDefault && (defaults === null || admitsOnlyTheDefault(entries, defaults, roles)))
    return null;
  return (
    <Group
      gap={CHIP_GAP}
      wrap="wrap"
      data-testid={testId}
      style={{ maxHeight: RESTRICTED_CELL_MAX_HEIGHT, overflowY: "auto" }}
    >
      {topmostEntries(entries, roles).map((entry) => (
        <RoleChip key={entry} entry={entry} roles={roles} testId={testId} />
      ))}
    </Group>
  );
}
