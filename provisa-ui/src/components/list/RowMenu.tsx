// Copyright (c) 2026 Kenneth Stott
// Canary: b792f95f-7c3e-4ea0-9d0c-eda699d1324b
// Canary: placeholder
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2277 rule 13: a list row's actions are one overflow menu, its last cell, carrying the actions
// of the row's panel head so they work without opening the row. No row draws a button of its own
// (rowMenuGuard.test.ts). The menu is the row's actions cell (`ListActions`), pinned at the row's
// visible end; its column's header is `ListActionsHead`. The page builds one `RowAction[]` per
// object and gives it to both the row's menu and its panel head (PanelRowActions), so the two
// cannot differ (panelRowActionsGuard.test.ts).

import { useState, type MouseEvent, type ReactNode } from "react";
import { ActionIcon, Menu, Text } from "@mantine/core";
import { Ellipsis } from "lucide-react";
import { useTranslation } from "react-i18next";
import { ConfirmDialog } from "../ConfirmDialog";
import { ListActions } from "./ListTable";

/** One action of a row: an item of its menu. */
export interface RowAction {
  /** Unique within the row; the item's test id is `<menu testId>-<id>` unless `testId` is set. */
  id: string;
  label: string;
  icon?: ReactNode;
  /**
   * Runs the action. A delete (`deletes`) resolves once the object is deleted and the list read
   * again without it, resolves `false` where the page refused and said why itself, and rejects
   * with the reason where it failed (PanelDelete's `onDelete`).
   */
  onSelect: () => void | Promise<boolean | void>;
  /** Drawn in red: it removes or ends something. */
  danger?: boolean;
  /**
   * REQ-2198: it deletes the row's object. In the panel's head (PanelRowActions) it is the
   * panel's Delete: the panel is locked and the row marked until it settles. It needs `confirm`.
   */
  deletes?: boolean;
  /** Why the action cannot be taken now, said under its label; the item is then disabled. */
  disabledReason?: string;
  /** Asked before the action runs (a delete, a withdraw). */
  confirm?: { title: string; consequence: string; confirmLabel?: string };
  testId?: string;
}

export interface RowMenuProps {
  /** The row's actions, in the order the panel head shows them. None: the cell is empty. */
  actions: readonly RowAction[];
  /** The row's object, as its name cell shows it: the menu is "Actions for <name>". */
  name: string;
  testId?: string;
}

// The row's own click (open its detail) does not also fire for a click on the menu: React carries
// events from the menu's portal up through the row.
const keepFromRow = (e: MouseEvent) => e.stopPropagation();

export function RowMenu({ actions, name, testId }: RowMenuProps) {
  const { t } = useTranslation();
  const [asking, setAsking] = useState<RowAction | null>(null);
  const itemTestId = (a: RowAction) =>
    a.testId ?? (testId === undefined ? undefined : `${testId}-${a.id}`);
  return (
    <ListActions>
      {actions.length > 0 && (
        <div onClick={keepFromRow}>
          <Menu position="bottom-end" withinPortal transitionProps={{ duration: 0 }}>
            <Menu.Target>
              <ActionIcon
                variant="subtle"
                size="sm"
                aria-label={t("rowMenu.label", { name })}
                data-testid={testId}
              >
                <Ellipsis size={16} aria-hidden />
              </ActionIcon>
            </Menu.Target>
            <Menu.Dropdown
              onClick={keepFromRow}
              data-testid={testId === undefined ? undefined : `${testId}-menu`}
            >
              {actions.map((a) => (
                <Menu.Item
                  key={a.id}
                  leftSection={a.icon}
                  color={a.danger ? "red" : undefined}
                  disabled={a.disabledReason !== undefined}
                  data-testid={itemTestId(a)}
                  onClick={() => (a.confirm ? setAsking(a) : void a.onSelect())}
                >
                  {a.label}
                  {a.disabledReason !== undefined && (
                    <Text size="xs" c="dimmed">
                      {a.disabledReason}
                    </Text>
                  )}
                </Menu.Item>
              ))}
            </Menu.Dropdown>
          </Menu>
          {asking?.confirm && (
            <ConfirmDialog
              opened
              title={asking.confirm.title}
              consequence={asking.confirm.consequence}
              confirmLabel={asking.confirm.confirmLabel}
              destructive={asking.danger === true}
              testId={itemTestId(asking)}
              onCancel={() => setAsking(null)}
              onConfirm={async () => {
                await asking.onSelect();
                setAsking(null);
              }}
            />
          )}
        </div>
      )}
    </ListActions>
  );
}
