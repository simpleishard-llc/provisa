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
// role list (visible_to), under the label Restricted to. It names the roles the restriction lists,
// each as a chip (the roles named, not the roles that inherit them: security/inheritance.py). A
// chip whose role has descendants carries a +N button that shows, in place after it, the roles the
// restriction admits by inheritance; collapsed by default. The cell is at most three chip rows tall
// and scrolls inside itself beyond that. The list is an allow-list: one equal (as a set) to the org's
// default read roles shows nothing, one that differs shows its roles, and an empty one admits no
// role and says so.

import { Fragment, useState } from "react";
import { useTranslation } from "react-i18next";
import { Badge, Group, Text } from "@mantine/core";
import { grantLabel, grantParts } from "../lib/grants";
import { EntityLink } from "./EntityLink";
import { Tip } from "./Tip";
import { inheritingRoles, type RoleNode } from "./restrictedToRoles";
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
function EntryRoles({ entry }: { entry: string }) {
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
        // A badge drawn as a button, so the +N is a chip row's height and the cap stays three rows.
        <Badge
          component="button"
          type="button"
          size="sm"
          variant="transparent"
          color="gray"
          style={{ cursor: "pointer" }}
          aria-expanded={open}
          aria-label={t(
            open ? "restrictedToCell.hideInheriting" : "restrictedToCell.showInheriting",
            {
              count: inheriting.length,
              role: label,
            },
          )}
          data-testid={`${testId}-more-${entry}`}
          // The cell sits in a list row whose click opens the row: the button only expands.
          onClick={(e) => {
            e.stopPropagation();
            setOpen(!open);
          }}
        >
          {`+${inheriting.length}`}
        </Badge>
      )}
      {open &&
        inheriting.map((role) => (
          <Tip key={role} text={t("restrictedToCell.inheritsFrom", { role: label })}>
            <Badge
              size="sm"
              variant="outline"
              color="gray"
              ff="monospace"
              style={{ ...chipStyle, opacity: 0.75 }}
              data-testid={`${testId}-inherited-${entry}-${role}`}
            >
              <EntityLink kind="role" id={role}>
                {role}
              </EntityLink>
            </Badge>
          </Tip>
        ))}
    </>
  );
}

/** Whether `entries` names exactly the roles of `defaults`, in any order. */
function isOrgDefault(entries: readonly string[], defaults: readonly string[]): boolean {
  const named = new Set(entries);
  const expected = new Set(defaults);
  return named.size === expected.size && [...named].every((e) => expected.has(e));
}

/**
 * A role list's cell (REQ-2365). A list equal to the org's default read roles shows nothing; an
 * empty list admits no role and says "No role"; any other list shows its roles. Nothing is shown
 * until the default read roles are read. A null list is not this cell's to show (the caller says it
 * is withheld). `roles` is the roles list the page loaded, their parents placing each under the
 * roles it inherits from.
 */
export function RestrictedToCell({
  entries,
  roles,
  testId = "restricted-to",
}: {
  entries: readonly string[];
  roles: readonly RoleNode[];
  testId?: string;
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
  if (defaults === null || isOrgDefault(entries, defaults)) return null;
  return (
    <Group
      gap={CHIP_GAP}
      wrap="wrap"
      data-testid={testId}
      style={{ maxHeight: RESTRICTED_CELL_MAX_HEIGHT, overflowY: "auto" }}
    >
      {entries.map((entry) => (
        <RoleChip key={entry} entry={entry} roles={roles} testId={testId} />
      ))}
    </Group>
  );
}
