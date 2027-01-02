// Copyright (c) 2026 Kenneth Stott
// Canary: e543ae8e-e352-4f5f-b33a-1b42cc4a0ec4
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2378: a table's computed columns, listed in its Columns section after its own columns: each
// is marked computed and shows its expression in place of the attributes a tab edits. The editor
// adds, edits and removes them; the table's one Save sends them, checked by the server then.

import { useState } from "react";
import { useTranslation } from "react-i18next";
import { ActionIcon, Badge, Button, Group, Table, Text, TextInput } from "@mantine/core";
import { Pencil, X } from "lucide-react";
import type { ComputedColumn, CopiedTag } from "../../types/admin";
import { ModalLayout } from "../../components/modal/ModalLayout";
import { FormField, FormFooter, FormLayout } from "../../components/form/FormLayout";
import { CodeEditorField } from "../../components/CodeEditorField";
import { shownType } from "../../irTypes";
import { TagControl } from "../../components/TagControl";
import { CopiedTagsNote } from "./CopiedTagsField";
import { CreateButton } from "../../components/CreateButton";

/** The rows of a column table holding the computed columns. `width` is the table's column count;
 * with `onChange` each row has its edit and remove actions at the end of its expression cell. */
export function ComputedColumnRows({
  computed,
  shown,
  width,
  typed = false,
  tagged,
  onEdit,
  onChange,
}: {
  computed: ComputedColumn[];
  /** The table whose columns these are, where each row shows and edits its tags as a stored
   * column's row does (REQ-2378). */
  tagged?: { tableId: number; readOnly: boolean; copied?: CopiedTag[] | null };
  /** The places in ``computed`` of the columns the list's page holds (REQ-2367). */
  shown: number[];
  width: number;
  /** Whether the tab in view shows each column's type, in the cell after its name. */
  typed?: boolean;
  /** Opens the dialog editing the column at this index. */
  onEdit?: (index: number) => void;
  onChange?: (next: ComputedColumn[]) => void;
}) {
  const { t } = useTranslation();
  if (shown.length === 0) return null;
  const editable = onChange !== undefined && onEdit !== undefined;
  return (
    <>
      <Table.Tr data-testid="computed-columns-heading">
        <Table.Td colSpan={width}>
          <Text size="sm" fw={600}>
            {t("computedColumns.title")}
          </Text>
        </Table.Td>
      </Table.Tr>
      {shown
        .map((i) => ({ c: computed[i], i }))
        .map(({ c, i }) => (
          <Table.Tr key={`${i}-${c.name}`} data-testid={`computed-column-${c.name}`}>
            <Table.Td>
              <code>{c.name}</code>
              <Badge
                ml="0.4rem"
                size="xs"
                variant="light"
                color="grape"
                style={{ fontFamily: "monospace" }}
                data-testid="computed-badge"
              >
                {t("computedColumns.badge")}
              </Badge>{" "}
              {tagged && (
                <TagControl
                  objectType="column"
                  tableId={tagged.tableId}
                  columnName={c.name}
                  readOnly={tagged.readOnly}
                  piiTerm={c.piiTerm}
                />
              )}
              {tagged && <CopiedTagsNote tags={tagged.copied} column={c.name} />}
            </Table.Td>
            {typed && (
              <Table.Td ff="monospace" data-testid={`computed-column-type-${c.name}`}>
                {shownType(c.dataType)}
              </Table.Td>
            )}
            <Table.Td colSpan={Math.max(1, width - (typed ? 2 : 1))}>
              <Group gap="xs" wrap="nowrap" justify="space-between" align="center">
                <Text span ff="monospace" size="sm">
                  {c.expression}
                </Text>
                {editable && (
                  <Group gap={4} wrap="nowrap">
                    <ActionIcon
                      variant="subtle"
                      color="gray"
                      aria-label={t("computedColumns.edit", { name: c.name })}
                      onClick={() => onEdit(i)}
                      data-testid={`computed-column-edit-${c.name}`}
                    >
                      <Pencil size={14} />
                    </ActionIcon>
                    <ActionIcon
                      variant="subtle"
                      color="gray"
                      aria-label={t("computedColumns.remove", { name: c.name })}
                      onClick={() => onChange(computed.filter((_, idx) => idx !== i))}
                      data-testid={`computed-column-remove-${c.name}`}
                    >
                      <X size={14} />
                    </ActionIcon>
                  </Group>
                )}
              </Group>
            </Table.Td>
          </Table.Tr>
        ))}
    </>
  );
}

/** The editor's add button and the dialog it and a row's edit action open. `editing` is the index
 * being edited, "new" for an added one, or null when the dialog is closed. */
export function ComputedColumnEditor({
  computed,
  onChange,
  editing,
  setEditing,
}: {
  computed: ComputedColumn[];
  onChange: (next: ComputedColumn[]) => void;
  editing: number | "new" | null;
  setEditing: (editing: number | "new" | null) => void;
}) {
  const { t } = useTranslation();
  return (
    <>
      <CreateButton
        variant="light"
        size="xs"
        onClick={() => setEditing("new")}
        data-testid="computed-column-add"
        label={t("computedColumns.add")}
      />
      {editing !== null && (
        <ComputedColumnDialog
          initial={
            editing === "new"
              ? { name: "", expression: "", dataType: null, piiTerm: null }
              : computed[editing]
          }
          onClose={() => setEditing(null)}
          onApply={(column) => {
            onChange(
              editing === "new"
                ? [...computed, column]
                : computed.map((c, i) => (i === editing ? column : c)),
            );
            setEditing(null);
          }}
        />
      )}
    </>
  );
}

/** One computed column's name and expression. Apply puts it on the table's form; the server
 * checks the expression against the table's columns when the table is saved. */
function ComputedColumnDialog({
  initial,
  onClose,
  onApply,
}: {
  initial: ComputedColumn;
  onClose: () => void;
  onApply: (column: ComputedColumn) => void;
}) {
  const { t } = useTranslation();
  const [name, setName] = useState(initial.name);
  const [expression, setExpression] = useState(initial.expression);
  const complete = name.trim() !== "" && expression.trim() !== "";
  return (
    <ModalLayout
      opened
      onClose={onClose}
      size="lg"
      title={initial.name ? t("computedColumns.editTitle") : t("computedColumns.addTitle")}
    >
      <FormLayout data-testid="computed-column-dialog">
        <FormField size="medium">
          <TextInput
            label={t("computedColumns.nameLabel")}
            value={name}
            onChange={(e) => setName(e.currentTarget.value)}
            required
            data-testid="computed-column-name"
          />
        </FormField>
        <FormField size="full" docs="configuration/#tables" help={t("computedColumns.help")}>
          <CodeEditorField
            label={t("computedColumns.expressionLabel")}
            value={expression}
            onChange={setExpression}
            language="sql"
            required
            placeholder="first_name || ' ' || last_name"
            data-testid="computed-column-expression"
          />
        </FormField>
        <FormFooter
          onCancel={onClose}
          action={
            <Button
              disabled={!complete}
              onClick={() =>
                onApply({
                  name: name.trim(),
                  expression: expression.trim(),
                  dataType: expression.trim() === initial.expression ? initial.dataType : null,
                  piiTerm: name.trim() === initial.name ? initial.piiTerm : null,
                })
              }
              data-testid="computed-column-apply"
            >
              {t("computedColumns.apply")}
            </Button>
          }
        />
      </FormLayout>
    </ModalLayout>
  );
}
