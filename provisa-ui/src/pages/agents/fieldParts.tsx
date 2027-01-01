// Copyright (c) 2026 Kenneth Stott
// Canary: 880993fe-be0f-442c-b1e6-621e5544b9a1
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// What the sections of an agent's form share: what each is given, and the heading of a list with
// what adds and removes its entries.

import { ActionIcon, Button, Divider, Title } from "@mantine/core";
import { ArrowDown, ArrowUp, X } from "lucide-react";
import { useTranslation } from "react-i18next";
import type { ActionArg } from "../../api/actions";
import { type AgentDefinition } from "../../api/agents";
import { FormField, LabelWithHelp } from "../../components/form/FormLayout";
import { useFormRead } from "../../components/form/formRead";
import type { DocsTarget } from "../../components/docsTarget";
import type { RoleNode } from "../../components/restrictedToRoles";

export interface AgentFieldChoices {
  domains: string[];
  roles: string[];
  commands: string[];
  /** The arguments each of the commands takes, by its name. */
  commandArguments: Readonly<Record<string, ActionArg[]>>;
  /** The agents there are, which are among the commands, and the roles as they inherit. */
  agents: AgentDefinition[];
  roleNodes: readonly RoleNode[];
}

export interface FieldsProps {
  agent: AgentDefinition;
  onChange: (change: Partial<AgentDefinition>) => void;
  choices: AgentFieldChoices;
}

/** Takes an entry of a list out of it. Not drawn where the form is read. */
export function Remove({ what, onRemove }: { what: string; onRemove: () => void }) {
  const { t } = useTranslation();
  if (useFormRead()) return null;
  return (
    <ActionIcon
      variant="subtle"
      color="red"
      aria-label={t("agents.remove", { what })}
      onClick={onRemove}
    >
      <X size={14} />
    </ActionIcon>
  );
}

export function Add({
  label,
  onAdd,
  testId,
  disabled,
}: {
  label: string;
  onAdd: () => void;
  testId: string;
  disabled?: boolean;
}) {
  if (useFormRead()) return null;
  return (
    <FormField size="full">
      <Button variant="subtle" size="xs" onClick={onAdd} disabled={disabled} data-testid={testId}>
        {label}
      </Button>
    </FormField>
  );
}

/** The buttons that move an entry of a list up and down. */
export function MoveButtons({
  what,
  at,
  count,
  onMove,
}: {
  what: string;
  at: number;
  count: number;
  onMove: (to: number) => void;
}) {
  const { t } = useTranslation();
  return (
    <>
      <ActionIcon
        variant="subtle"
        aria-label={t("agents.moveUp", { what })}
        disabled={at === 0}
        onClick={() => onMove(at - 1)}
      >
        <ArrowUp size={14} />
      </ActionIcon>
      <ActionIcon
        variant="subtle"
        aria-label={t("agents.moveDown", { what })}
        disabled={at === count - 1}
        onClick={() => onMove(at + 1)}
      >
        <ArrowDown size={14} />
      </ActionIcon>
    </>
  );
}

/** The heading of a list; read, as every form read heads its fields, and none over no entries. */
export function ListHeading({
  children,
  count,
  help,
  docs,
}: {
  children: string;
  count: number;
  help?: string;
  docs?: DocsTarget;
}) {
  if (useFormRead())
    return count === 0 ? null : (
      <FormField size="full">
        <Divider label={children} />
      </FormField>
    );
  return (
    <FormField size="full">
      <Title order={5}>
        {help === undefined ? children : <LabelWithHelp label={children} help={help} docs={docs} />}
      </Title>
    </FormField>
  );
}
