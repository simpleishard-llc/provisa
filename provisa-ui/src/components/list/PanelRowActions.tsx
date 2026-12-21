// Copyright (c) 2026 Kenneth Stott
// Canary: bc20cce9-3f24-4e0a-ba98-f631e508d5a0
// Canary: placeholder
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2277 rule 13: a row's menu (RowMenu) carries the same actions as its panel's head. The page
// builds one `RowAction[]` per object and gives it to both: RowMenu draws it as the row's menu,
// this draws it in the panel's head (PanelActions), each action an icon named by its label, in
// the same order. A delete (`deletes`) is the panel's Delete (PanelDelete, REQ-2198): the panel is
// locked and the row marked until it settles. The guard: panelRowActionsGuard.test.ts.
// Under the head it lays the panel's body out with PanelBody (REQ-2277 rule 7), as TermHeadActions
// does: the caller gives the body's parts as children.

import { useState, type MouseEvent, type ReactNode } from "react";
import { ActionIcon, Group } from "@mantine/core";
import { ConfirmDialog } from "../ConfirmDialog";
import { Tip } from "../Tip";
import { PanelBody } from "./PanelBody";
import { PanelDelete } from "./PanelDelete";
import type { RowAction } from "./RowMenu";
import { PanelActions } from "./SplitPane";

export interface PanelRowActionsProps {
  /** The object's key, as its row in the list knows it (PanelDelete's `itemKey`). */
  itemKey: string | number;
  /** The same actions its row's menu carries. */
  actions: readonly RowAction[];
  /** Each action's test id is `<testId>-<id>` unless it sets its own. */
  testId?: string;
  /** The panel's body: its parts, set apart by the standard rhythm. */
  children: ReactNode;
}

export function PanelRowActions({ itemKey, actions, testId, children }: PanelRowActionsProps) {
  const [asking, setAsking] = useState<RowAction | null>(null);
  const idOf = (a: RowAction) =>
    a.testId ?? (testId === undefined ? undefined : `${testId}-${a.id}`);
  return (
    <>
      <PanelActions>
        <fieldset className="panel-action-set">
          <Group gap="xs">
            {actions.map((a) =>
              a.deletes ? (
                <HeadDelete key={a.id} action={a} itemKey={itemKey} testId={idOf(a)} />
              ) : (
                <Tip key={a.id} text={a.disabledReason ?? a.label} named={!a.disabledReason}>
                  {/* A disabled button takes no pointer: the tip is held by its wrapper. */}
                  <span>
                    <ActionIcon
                      aria-label={a.label}
                      color={a.danger ? "red" : undefined}
                      disabled={a.disabledReason !== undefined}
                      data-testid={idOf(a)}
                      onClick={(e: MouseEvent) => {
                        e.stopPropagation();
                        if (a.confirm) setAsking(a);
                        else void a.onSelect();
                      }}
                    >
                      {iconOf(a)}
                    </ActionIcon>
                  </span>
                </Tip>
              ),
            )}
          </Group>
        </fieldset>
      </PanelActions>
      {/* A dialog, not an action of the head: it stays out of the head's row and its (...) menu. */}
      {asking?.confirm && (
        <ConfirmDialog
          opened
          title={asking.confirm.title}
          consequence={asking.confirm.consequence}
          confirmLabel={asking.confirm.confirmLabel}
          destructive={asking.danger === true}
          testId={idOf(asking)}
          onCancel={() => setAsking(null)}
          onConfirm={async () => {
            await asking.onSelect();
            setAsking(null);
          }}
        />
      )}
      <PanelBody>{children}</PanelBody>
    </>
  );
}

/** A head action is an icon (PanelHeadStyle); its label names it and is its tip. */
function iconOf(action: RowAction) {
  if (action.icon === undefined) {
    throw new Error(`RowAction "${action.id}" has no icon for the panel's head`);
  }
  return action.icon;
}

function HeadDelete({
  action,
  itemKey,
  testId,
}: {
  action: RowAction;
  itemKey: string | number;
  testId?: string;
}) {
  if (!action.confirm) {
    // RowAction's contract: a delete is always asked first (REQ-2198).
    throw new Error(`RowAction "${action.id}" deletes but has no confirm`);
  }
  return (
    <PanelDelete
      itemKey={itemKey}
      title={action.confirm.title}
      consequence={action.confirm.consequence}
      confirmLabel={action.confirm.confirmLabel}
      ariaLabel={action.label}
      testId={testId}
      icon={action.icon}
      disabled={action.disabledReason !== undefined}
      tip={action.disabledReason}
      onDelete={async () => action.onSelect()}
    />
  );
}
