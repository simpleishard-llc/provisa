// Copyright (c) 2026 Kenneth Stott
// Canary: 5b91e270-9f43-4fc9-a236-fc4338c68237
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

import { Check, ChevronDown, X } from "lucide-react";
import { ActionIcon, Button, Menu, Text } from "@mantine/core";
import { useTranslation } from "react-i18next";
import type { SqlCanvasModel, SqlJoinType } from "../../api/admin";
import type { Point } from "./tableRoutes";

const JOIN_TYPES: SqlJoinType[] = ["inner", "left", "right", "full"];

/** REQ-2429: a join's type on its line, and the menu that changes it. The types are named by
 * their SQL words, each with the rows it keeps: left and right are the statement's, not where the
 * cards sit. */
function JoinTypeMenu({
  id,
  type,
  joined,
  disabled,
  onChoose,
}: {
  id: string;
  type: SqlJoinType;
  joined: string;
  disabled: boolean;
  onChoose: (type: SqlJoinType) => void;
}) {
  const { t } = useTranslation();
  return (
    <Menu position="bottom" withinPortal transitionProps={{ duration: 0 }}>
      <Menu.Target>
        <Button
          size="compact-xs"
          variant="subtle"
          fz="0.66rem"
          rightSection={<ChevronDown size={10} />}
          disabled={disabled}
          aria-label={t("sqlJoinCanvas.changeJoinType", { type: type.toUpperCase() })}
          data-testid={`canvas-join-type-${id}`}
        >
          {type.toUpperCase()}
        </Button>
      </Menu.Target>
      <Menu.Dropdown>
        {JOIN_TYPES.map((offered) => (
          <Menu.Item
            data-changes="false"
            key={offered}
            aria-current={offered === type}
            leftSection={
              <Check size={12} style={{ visibility: offered === type ? "visible" : "hidden" }} />
            }
            onClick={() => {
              if (offered !== type) onChoose(offered);
            }}
            data-testid={`canvas-join-type-option-${offered}`}
          >
            <Text fz="0.75rem" ff="monospace">
              {`${offered.toUpperCase()} JOIN`}
            </Text>
            <Text fz="0.7rem" c="var(--text-muted)">
              {t(`sqlJoinCanvas.joinKeeps.${offered}`, { table: joined })}
            </Text>
          </Menu.Item>
        ))}
      </Menu.Dropdown>
    </Menu>
  );
}

/** What stands at the middle of a join's line: whether it is approved, its type, its removal. */
export function JoinLabel({
  id,
  join,
  at,
  disabled,
  onChoose,
  onRemove,
}: {
  id: string;
  join: SqlCanvasModel["joins"][number];
  at: Point;
  disabled: boolean;
  onChoose: (type: SqlJoinType) => void;
  onRemove: () => void;
}) {
  const { t } = useTranslation();
  return (
    <div
      style={{
        position: "absolute",
        left: at.x,
        top: at.y,
        transform: "translate(-50%, -50%)",
        zIndex: 20,
        display: "flex",
        alignItems: "center",
        gap: "0.25rem",
        background: "var(--surface)",
        border: `1px ${join.approved ? "solid" : "dashed"} var(--border)`,
        borderRadius: "12px",
        padding: "2px 6px",
        fontSize: "0.68rem",
        boxShadow: "0 1px 4px rgba(0,0,0,0.15)",
      }}
    >
      {!join.approved && (
        <Text
          span
          fz="0.66rem"
          c="var(--warning, #d08000)"
          data-testid={`canvas-join-unapproved-${id}`}
        >
          {t("sqlJoinCanvas.notApproved")}
        </Text>
      )}
      {join.type !== null && (
        <JoinTypeMenu
          id={id}
          type={join.type}
          joined={join.joined}
          disabled={disabled}
          onChoose={onChoose}
        />
      )}
      <ActionIcon
        data-changes="false"
        type="button"
        variant="transparent"
        size="xs"
        c="var(--text-muted)"
        aria-label={t("sqlJoinCanvas.removeJoin")}
        data-testid={`canvas-join-remove-${id}`}
        disabled={disabled}
        onClick={onRemove}
      >
        <X size={11} />
      </ActionIcon>
    </div>
  );
}
