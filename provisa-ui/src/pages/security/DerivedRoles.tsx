// Copyright (c) 2026 Kenneth Stott
// Canary: 220ec6b0-4686-4e9c-a912-768923663e7e
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2078, REQ-2079: derived roles in the Roles list. Each attribute the org declares is a parent
// role, marked derived, with a value role (region__eu) under it for each value it has been seen
// with. Its panel shows the attribute, its description, the values seen and what names it; it
// carries no grant controls, since a derived role holds no rights and is never granted by hand.

import { useState } from "react";
import { useTranslation } from "react-i18next";
import { ActionIcon, Badge, Group, Table, Text, TextInput, Textarea } from "@mantine/core";
import { Pencil } from "lucide-react";
import {
  deleteDerivedRole,
  saveDerivedRole,
  type DeclaredDerivedRole as DerivedRole,
} from "../../api/admin";
import { useAuth } from "../../context/AuthContext";
import { DetailFields } from "../../components/detail/DetailFields";
import {
  FormField,
  FormFooter,
  FormIdentifiers,
  FormLayout,
} from "../../components/form/FormLayout";
import { ListItems, ListPager, ListRow } from "../../components/list/ListTable";
import { useListSortGroup, type ListColumn } from "../../components/list/useListSortGroup";
import { useCapability } from "../../hooks/useCapability";
import { PanelActions } from "../../components/list/SplitPane";
import { PanelDelete } from "../../components/list/PanelDelete";
import { PanelDuplicate } from "../../components/list/PanelDuplicate";
import { Tip } from "../../components/Tip";
import { SEPARATOR, type DerivedPick } from "../../hooks/useDerivedRoles";
import { derivedRoleMatches } from "./roleRowTexts";

/** A derived role's key in the roles list, apart from the plain roles' ids (REQ-2198). */
const derivedRowKey = (attribute: string) => `derived:${attribute}`;

type DerivedListRow = { d: DerivedRole; value: string | null };

/**
 * The list rows of the derived roles that match ``search``: each parent, then its value roles.
 * REQ-2367: they page as one list, the pager in the last row.
 */
export function DerivedRoleRows({
  roles,
  search,
  picked,
  onPick,
}: {
  roles: DerivedRole[];
  search: string;
  picked: DerivedPick | null;
  onPick: (pick: DerivedPick) => void;
}) {
  const { t } = useTranslation();
  const rows: DerivedListRow[] = roles
    .filter((d) => derivedRoleMatches(d, search, t))
    .flatMap((d) => [{ d, value: null }, ...d.values.map((value) => ({ d, value }))]);
  const state = useListSortGroup(rows, NO_COLUMNS, "derived-roles");
  return (
    <>
      <ListItems
        state={state}
        colSpan={4}
        rowKey={({ d, value }) => `${d.attribute}\u0000${value ?? ""}`}
        render={({ d, value }) =>
          value === null ? (
            <DerivedParentRow d={d} picked={picked} onPick={onPick} />
          ) : (
            <DerivedValueRow d={d} value={value} picked={picked} onPick={onPick} />
          )
        }
      />
      {state.pageCount > 1 && (
        <Table.Tr>
          <Table.Td colSpan={4}>
            <ListPager state={state} />
          </Table.Td>
        </Table.Tr>
      )}
    </>
  );
}

const NO_COLUMNS: ListColumn<DerivedListRow>[] = [];

interface DerivedRowProps {
  d: DerivedRole;
  picked: DerivedPick | null;
  onPick: (pick: DerivedPick) => void;
}

const isPickedBy = (picked: DerivedPick | null, d: DerivedRole, value: string | null) =>
  picked !== null && picked.attribute === d.attribute && picked.value === value;

function DerivedParentRow({ d, picked, onPick }: DerivedRowProps) {
  const { t } = useTranslation();
  return (
    <ListRow
      itemKey={derivedRowKey(d.attribute)}
      testId={`derived-role-row-${d.attribute}`}
      selected={isPickedBy(picked, d, null)}
      onClick={() => onPick({ attribute: d.attribute, value: null })}
    >
      <Table.Td>
        <Group gap={6} wrap="nowrap">
          <span>{d.attribute}</span>
          <Badge size="xs" variant="light" data-testid={`derived-badge-${d.attribute}`}>
            {t("securityPage.derivedBadge")}
          </Badge>
        </Group>
      </Table.Td>
      <Table.Td>{t("securityPage.derivedNoRights")}</Table.Td>
      <Table.Td>{t("securityPage.derivedNoDomains")}</Table.Td>
      <Table.Td>{d.description}</Table.Td>
    </ListRow>
  );
}

function DerivedValueRow({ d, value, picked, onPick }: DerivedRowProps & { value: string }) {
  const { t } = useTranslation();
  return (
    <ListRow
      testId={`derived-value-row-${d.attribute}${SEPARATOR}${value}`}
      selected={isPickedBy(picked, d, value)}
      onClick={() => onPick({ attribute: d.attribute, value })}
    >
      <Table.Td className="derived-value-cell">{`${d.attribute}${SEPARATOR}${value}`}</Table.Td>
      <Table.Td>{t("securityPage.derivedNoRights")}</Table.Td>
      <Table.Td>{t("securityPage.derivedNoDomains")}</Table.Td>
      <Table.Td>{t("securityPage.valueRoleHeld", { attribute: d.attribute, value })}</Table.Td>
    </ListRow>
  );
}

/** The form that declares a derived role: the attribute and what it is for. */
export function DerivedRoleNewForm({
  onSaved,
  onCancel,
  seed,
}: {
  onSaved: (attribute: string) => Promise<void>;
  onCancel: () => void;
  /** A duplicate's starting values; absent, the form opens empty. */
  seed?: { attribute: string; description: string };
}) {
  const { t } = useTranslation();
  const { rebind } = useAuth();
  const [attribute, setAttribute] = useState(seed?.attribute ?? "");
  const [description, setDescription] = useState(seed?.description ?? "");
  const [problem, setProblem] = useState<string | null>(null);
  const save = async () => {
    setProblem(null);
    try {
      await saveDerivedRole(attribute.trim(), description.trim());
      // The roles the caller holds follow the list: re-read, so the role picker shows them now.
      await rebind();
      await onSaved(attribute.trim().toLowerCase());
    } catch (e) {
      setProblem(e instanceof Error ? e.message : String(e));
    }
  };
  return (
    <FormLayout data-testid="derived-role-form">
      <Text size="sm" c="dimmed">
        {t("securityPage.derivedRolesHelp")}
      </Text>
      <FormIdentifiers>
        <FormField
          size="medium"
          docs="security/#derived-roles"
          help={t("securityPage.derivedAttributeHelp")}
        >
          <TextInput
            label={t("securityPage.derivedAttribute")}
            placeholder={t("securityPage.attributesPlaceholder")}
            required
            value={attribute}
            onChange={(e) => setAttribute(e.target.value)}
            data-testid="derived-role-attribute"
          />
        </FormField>
      </FormIdentifiers>
      <FormField
        size="full"
        docs="security/#descriptions"
        help={t("securityPage.roleDescriptionHelp")}
      >
        <Textarea
          label={t("securityPage.roleDescription")}
          required
          autosize
          minRows={2}
          value={description}
          onChange={(e) => setDescription(e.target.value)}
          data-testid="derived-role-description"
        />
      </FormField>
      <FormFooter
        panel
        problem={problem ?? undefined}
        onSave={save}
        onCancel={onCancel}
        saveProps={{
          "data-testid": "save-derived-role",
          disabled: !attribute.trim() || !description.trim(),
        }}
      />
    </FormLayout>
  );
}

/** A derived parent role's detail: read, or its description edited; or a value role's line. */
export function DerivedRoleDetail({
  role,
  value,
  onChanged,
  onDeleted,
  onDuplicate,
}: {
  role: DerivedRole;
  value: string | null;
  onChanged: () => Promise<void>;
  onDeleted: () => Promise<void>;
  /** Opens the declare form filled from this role (its description; not its values or uses). */
  onDuplicate: () => void;
}) {
  // REQ-1327: defining a role asks user_management.
  const mayDefine = useCapability("user_management");
  const { t } = useTranslation();
  const { rebind } = useAuth();
  const [editing, setEditing] = useState(false);
  const [description, setDescription] = useState(role.description);
  const [problem, setProblem] = useState<string | null>(null);

  if (value !== null) {
    return (
      <DetailFields
        testId={`value-role-read-${role.attribute}${SEPARATOR}${value}`}
        fields={[
          { label: t("securityPage.roleId"), value: `${role.attribute}${SEPARATOR}${value}` },
          {
            label: t("securityPage.roleDescription"),
            value: t("securityPage.valueRoleHeld", { attribute: role.attribute, value }),
          },
          { label: t("securityPage.derivedFrom"), value: role.attribute },
        ]}
      />
    );
  }

  const save = async () => {
    setProblem(null);
    try {
      await saveDerivedRole(role.attribute, description.trim());
      await onChanged();
      setEditing(false);
    } catch (e) {
      setProblem(e instanceof Error ? e.message : String(e));
    }
  };
  // REQ-2198: the panel's Delete (PanelDelete) shows the delete's progress and says why one
  // failed; it resolves once the list is read again without the role.
  const remove = async () => {
    setProblem(null);
    await deleteDerivedRole(role.attribute);
    await rebind();
    await onDeleted();
  };

  if (editing) {
    return (
      <FormLayout data-testid={`derived-role-edit-${role.attribute}`}>
        <FormField
          size="full"
          docs="security/#descriptions"
          help={t("securityPage.roleDescriptionHelp")}
        >
          <Textarea
            label={t("securityPage.roleDescription")}
            required
            autosize
            minRows={2}
            value={description}
            onChange={(e) => setDescription(e.target.value)}
            data-testid="derived-role-description"
          />
        </FormField>
        <FormFooter
          panel
          problem={problem ?? undefined}
          onSave={save}
          onCancel={() => {
            setDescription(role.description);
            setEditing(false);
          }}
          saveProps={{ "data-testid": "save-derived-role", disabled: !description.trim() }}
        />
      </FormLayout>
    );
  }

  return (
    <>
      {mayDefine && (
        <PanelActions>
          <fieldset className="panel-action-set">
            <Group gap="xs">
              <Tip text={t("securityPage.edit")} named>
                <ActionIcon
                  aria-label={t("securityPage.edit")}
                  data-testid={`edit-derived-role-${role.attribute}`}
                  onClick={() => setEditing(true)}
                >
                  <Pencil size={14} />
                </ActionIcon>
              </Tip>
              <PanelDuplicate
                name={role.attribute}
                onDuplicate={onDuplicate}
                testId={`duplicate-derived-role-${role.attribute}`}
              />
              <PanelDelete
                itemKey={derivedRowKey(role.attribute)}
                title={t("securityPage.deleteDerivedTitle", { id: role.attribute })}
                consequence={t("securityPage.deleteDerivedConsequence")}
                ariaLabel={t("securityPage.delete")}
                testId={`delete-derived-role-${role.attribute}`}
                onDelete={remove}
              />
            </Group>
          </fieldset>
        </PanelActions>
      )}
      {problem && (
        <Text c="red" size="sm" role="alert">
          {problem}
        </Text>
      )}
      <DetailFields
        testId={`derived-role-read-${role.attribute}`}
        fields={[
          { label: t("securityPage.derivedAttribute"), value: role.attribute },
          { label: t("securityPage.roleDescription"), value: role.description },
          {
            label: t("securityPage.derivedValuesSeen"),
            value:
              role.values.length > 0
                ? role.values.map((v) => `${role.attribute}${SEPARATOR}${v}`).join(", ")
                : t("securityPage.derivedNoValuesYet"),
            testId: `derived-values-${role.attribute}`,
          },
          {
            label: t("securityPage.derivedUsedBy"),
            value:
              role.uses.length > 0
                ? role.uses.map((u) => (
                    <span key={`${u.kind}:${u.name}`} className="role-session-value">
                      {t(`securityPage.useKind.${u.kind}`)} {u.name}
                    </span>
                  ))
                : t("securityPage.derivedUnused"),
            testId: `derived-uses-${role.attribute}`,
          },
        ]}
      />
    </>
  );
}
