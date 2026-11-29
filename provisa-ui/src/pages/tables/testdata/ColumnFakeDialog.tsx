// Copyright (c) 2026 Kenneth Stott
// Canary: 67fbc635-e808-4465-bb25-7ee60c3dbc53
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

import { Button, Switch, Text } from "@mantine/core";
import { ModalLayout } from "../../../components/modal/ModalLayout";
import { useEffect, useState } from "react";
import { useTranslation } from "react-i18next";
import { checkColumnFake, proposeFakes, type FakeCatalog } from "../../../api/fakes";
import { Tip } from "../../../components/Tip";
import { holdsJson, stableBlock, stableReasonKey } from "./declaration";
import type { RegisteredTable, TableColumn } from "../../../types/admin";
import { FakePicker } from "./FakePicker";
import { FormChecks, FormField, FormFooter, FormLayout } from "../../../components/form/FormLayout";
import { CodeEditorField } from "../../../components/CodeEditorField";

const CHECK_DELAY_MS = 400;

// REQ-1494: one column's test data -- its fake (shown by faked reads), whether it is stable, and
// its synthetic rule (used by synthetic generation only) -- each checked by the server as typed,
// so a declaration the save would refuse is refused here, by name. The lists offer only what the
// column's family can hold, and Stable only a fake that can be stable, with the reason why not.
export function ColumnFakeDialog({
  table,
  column,
  catalog,
  onClose,
  onSave,
}: {
  table: RegisteredTable;
  column: TableColumn;
  catalog: FakeCatalog;
  onClose: () => void;
  onSave: (fake: string, rule: string, stable: boolean) => void;
}) {
  const { t } = useTranslation();
  const [fake, setFakeText] = useState(column.fake ?? "");
  const [rule, setRule] = useState(column.syntheticRule ?? "");
  const [stable, setStable] = useState(!!column.fakeStable);
  // The family the server names for the column's type, asked with the catalog.
  const family = catalog.typeFamilies[column.dataType ?? ""];
  const blocked = stableBlock(catalog, fake);
  // A fake that cannot be stable turns Stable off.
  const setFake = (next: string) => {
    setFakeText(next);
    if (stableBlock(catalog, next)) setStable(false);
  };
  const stableNow = stable && blocked === null;
  const [refusal, setRefusal] = useState<string | null>(null);
  const [note, setNote] = useState<string | null>(null);
  // REQ-1494: this column's proposal from the table's latest profile run.
  const fill = () => {
    proposeFakes(table.id)
      .then((p) => {
        const proposal = p.columns[column.columnName];
        if (proposal?.fake) setFake(proposal.fake);
        if (proposal?.syntheticRule) setRule(proposal.syntheticRule);
        setNote(
          proposal
            ? null
            : p.unmatchedPii.includes(column.columnName)
              ? t("testData.noConfidentMatch")
              : t("testData.noProposal"),
        );
      })
      .catch((e: Error) => setNote(e.message));
  };
  useEffect(() => {
    const timer = setTimeout(() => {
      checkColumnFake({
        tableId: table.id,
        tableName: table.tableName,
        column: column.columnName,
        dataType: column.dataType ?? "",
        fake: fake.trim() || null,
        syntheticRule: rule.trim() || null,
        stable: stableNow,
      })
        .then(() => setRefusal(null))
        .catch((e: Error) => setRefusal(e.message));
    }, CHECK_DELAY_MS);
    return () => clearTimeout(timer);
  }, [fake, rule, stableNow, table.id, table.tableName, column.columnName, column.dataType]);
  // What Stable means, or why this fake cannot be: a disabled switch takes no pointer, so the
  // tip is on what holds it.
  const stableControl = (
    <FormChecks>
      <FormField size="short">
        <Tip
          text={blocked ? t(...stableReasonKey(blocked)) : t("testData.stableHint")}
          testId="testdata-dialog-stable-reason"
        >
          <span data-testid="testdata-dialog-stable-tip">
            <Switch
              label={t("testData.stable")}
              checked={stableNow}
              disabled={blocked !== null}
              onChange={(e) => setStable(e.currentTarget.checked)}
              data-testid="testdata-dialog-stable"
            />
          </span>
        </Tip>
      </FormField>
    </FormChecks>
  );
  return (
    <ModalLayout
      opened
      onClose={onClose}
      size="lg"
      title={t("testData.dialogTitle", { column: column.columnName })}
    >
      <FormLayout data-testid="testdata-dialog">
        {holdsJson(column.dataType) ? (
          <FormLayout data-testid="testdata-dialog-fake-section">
            <FormField
              size="full"
              docs="test-data/#declare-a-fake-on-a-column"
              help={t("testData.templateHint")}
            >
              <CodeEditorField
                label={t("testData.template")}
                value={fake}
                onChange={setFake}
                language="json"
                placeholder={t("testData.templatePlaceholder")}
                data-testid="testdata-dialog-template"
              />
            </FormField>
            {stableControl}
          </FormLayout>
        ) : (
          <FakePicker
            catalog={catalog}
            family={family}
            label={t("testData.fake")}
            value={fake}
            onChange={setFake}
            rule={false}
            testId="testdata-dialog-fake"
          >
            {/* About the fake above it, so it stays in its section, before the synthetic rule. */}
            {stableControl}
          </FakePicker>
        )}
        {stableNow &&
          column.fakeStable &&
          column.fakeStableVersion != null &&
          fake.trim() === column.fake && (
            <FormField size="full">
              <Text size="xs" c="dimmed" data-testid="testdata-dialog-stable-version">
                {t("testData.stableVersion", { version: column.fakeStableVersion })}
              </Text>
            </FormField>
          )}
        <FakePicker
          catalog={catalog}
          family={family}
          label={t("testData.syntheticRule")}
          value={rule}
          onChange={setRule}
          rule
          testId="testdata-dialog-rule"
        />
        {note && (
          <FormField size="full">
            <Text size="sm" c="dimmed" data-testid="testdata-dialog-note">
              {note}
            </Text>
          </FormField>
        )}
        {refusal && (
          <FormField size="full">
            <Text c="red" size="sm" data-testid="testdata-dialog-refusal">
              {refusal}
            </Text>
          </FormField>
        )}
        {/* Apply puts the declarations on the table's form, which saves them: it keeps its word,
            first; Cancel follows, then the helper that fills the boxes. */}
        <FormFooter
          onCancel={onClose}
          action={
            <Button
              disabled={refusal !== null}
              onClick={() => onSave(fake.trim(), rule.trim(), stableNow)}
              data-testid="testdata-dialog-save"
            >
              {t("testData.apply")}
            </Button>
          }
        >
          <Button variant="light" onClick={fill} data-testid="testdata-dialog-fill">
            {t("testData.fillFromProfile")}
          </Button>
        </FormFooter>
      </FormLayout>
    </ModalLayout>
  );
}
