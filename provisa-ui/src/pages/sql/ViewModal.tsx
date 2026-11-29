// Copyright (c) 2026 Kenneth Stott
// Canary: f55b478b-f744-47fa-82d4-b9fd6019e9ec
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

import React from "react";
import { useTranslation } from "react-i18next";
import {
  Alert,
  Box,
  Button,
  Checkbox,
  Group,
  Stack,
  Text,
  Textarea,
  TextInput,
  Title,
  useComputedColorScheme,
} from "@mantine/core";
import { Select } from "../../components/Select";
import { ModalLayout } from "../../components/modal/ModalLayout";
import { FormFooter } from "../../components/form/FormLayout";
import CodeMirror from "@uiw/react-codemirror";
import { oneDark } from "@codemirror/theme-one-dark";
import type { Extension } from "@codemirror/state";
import type { ViewColumnConfig } from "./types";
import type { Domain } from "../../types/admin";
import { RegionSelect } from "../../components/admin/RegionSelect";
import { isAssignableDomain } from "../../lib/internalDomains";

interface ViewModalProps {
  viewModal: boolean;
  setViewModal: React.Dispatch<React.SetStateAction<boolean>>;
  viewMsg: string;
  canCreateView: boolean;
  handleSaveView: () => void;
  viewSaving: boolean;
  viewId: string;
  setViewId: React.Dispatch<React.SetStateAction<string>>;
  viewDomainId: string;
  setViewDomainId: React.Dispatch<React.SetStateAction<string>>;
  viewHasParams: boolean;
  viewDescription: string;
  setViewDescription: React.Dispatch<React.SetStateAction<string>>;
  // REQ-1921: the view's region (null = none) and the org's regions (none = no field).
  viewRegion: string | null;
  setViewRegion: (region: string | null) => void;
  regions: string[];
  viewSqlNormalized: string;
  viewSqlExtensions: Extension[];
  domainMap: Record<string, Domain>;
  // REQ-1318: non-null when the SQL is a pure semantic metric query.
  metricViewInfo: { metric: string; dimensions: string[] } | null;
  saveAsMetricView: boolean;
  setSaveAsMetricView: React.Dispatch<React.SetStateAction<boolean>>;
  savedViewId: number | null;
  setSavedViewId: React.Dispatch<React.SetStateAction<number | null>>;
  setViewColumns: React.Dispatch<React.SetStateAction<ViewColumnConfig[]>>;
  onNavigateToViews: () => void;
  onCloseConfirmation: () => void;
}

export function ViewModal({
  viewModal,
  setViewModal,
  viewMsg,
  canCreateView,
  handleSaveView,
  viewSaving,
  viewId,
  setViewId,
  viewDomainId,
  setViewDomainId,
  viewHasParams,
  viewDescription,
  setViewDescription,
  viewRegion,
  setViewRegion,
  regions,
  viewSqlNormalized,
  viewSqlExtensions,
  domainMap,
  metricViewInfo,
  saveAsMetricView,
  setSaveAsMetricView,
  savedViewId,
  setSavedViewId,
  setViewColumns,
  onNavigateToViews,
  onCloseConfirmation,
}: ViewModalProps) {
  const { t } = useTranslation();
  // Follows the app colour scheme; undefined = CodeMirror's own light theme.
  const cmTheme = useComputedColorScheme("light") === "dark" ? oneDark : undefined;

  const closeConfirmation = () => {
    setSavedViewId(null);
    setViewModal(false);
    setViewColumns([]);
    onCloseConfirmation();
  };

  const domainOptions = Object.values(domainMap)
    .filter((d) => isAssignableDomain(d.id))
    .map((d) => ({
      value: d.id,
      label: d.description ? `${d.id} — ${d.description}` : d.id,
    }));

  return (
    <>
      <ModalLayout
        opened={viewModal}
        onClose={() => setViewModal(false)}
        title={
          <Title order={4} component="span">
            {canCreateView ? t("sqlViewModal.titleCreate") : t("sqlViewModal.titleRequest")}
          </Title>
        }
        size="90vw"
        data-testid="view-modal"
      >
        {!canCreateView && (
          <Alert color="yellow" mb="sm" style={{ flexShrink: 0 }}>
            {t("sqlViewModal.noPermissionNotice")}
          </Alert>
        )}
        <Stack gap="sm">
          <Group gap="sm" style={{ flexShrink: 0 }} grow>
            <TextInput
              label={t("sqlViewModal.alias")}
              required
              value={viewId}
              onChange={(e) => setViewId(e.target.value)}
              placeholder={t("sqlViewModal.aliasPlaceholder")}
              data-testid="view-alias-input"
            />
            <Select
              label={t("sqlViewModal.domain")}
              required
              value={viewDomainId || null}
              onChange={(v) => setViewDomainId(v ?? "")}
              placeholder={t("sqlViewModal.domainSelectPlaceholder")}
              data={domainOptions}
              data-testid="view-domain-select"
            />
          </Group>
          <Textarea
            label={t("sqlViewModal.description")}
            value={viewDescription}
            onChange={(e) => setViewDescription(e.target.value)}
            placeholder={t("sqlViewModal.descriptionPlaceholder")}
            rows={2}
            resize="vertical"
            style={{ flexShrink: 0 }}
            data-testid="view-description-input"
          />
          <RegionSelect
            value={viewRegion}
            onChange={setViewRegion}
            regions={regions}
            scope="view"
            testId="view-region-select"
          />
          {metricViewInfo && (
            <Checkbox
              size="xs"
              label={t("sqlViewModal.saveAsMetricView", { metric: metricViewInfo.metric })}
              checked={saveAsMetricView}
              onChange={(e) => setSaveAsMetricView(e.currentTarget.checked)}
              style={{ flexShrink: 0 }}
              data-testid="view-save-as-metric-checkbox"
            />
          )}
          {viewHasParams && (
            <Alert color="red" style={{ flexShrink: 0 }}>
              {t("sqlViewModal.hasParamsWarning")}
            </Alert>
          )}
          <Box
            style={{
              resize: "vertical",
              overflow: "auto",
              minHeight: 80,
              height: 120,
              flexShrink: 0,
            }}
          >
            <CodeMirror
              value={viewSqlNormalized}
              extensions={viewSqlExtensions}
              theme={cmTheme}
              editable={false}
              height="100%"
              basicSetup={{ lineNumbers: false, foldGutter: false }}
            />
          </Box>
        </Stack>
        <FormFooter
          action={
            <Button
              onClick={handleSaveView}
              disabled={viewSaving || !viewId.trim() || !viewDomainId.trim() || viewHasParams}
              loading={viewSaving}
              data-testid="save-view-button"
            >
              {viewSaving
                ? t("sqlViewModal.saving")
                : canCreateView
                  ? // REQ-2109: every setting of the view follows on the Views page.
                    t("registerTableForm.continue")
                  : t("sqlViewModal.submitRequest")}
            </Button>
          }
        >
          {viewMsg && (
            <Text
              size="xs"
              c={viewMsg.startsWith("Error") ? "var(--destructive)" : "var(--approve)"}
            >
              {viewMsg}
            </Text>
          )}
        </FormFooter>
      </ModalLayout>
      <ModalLayout
        opened={savedViewId !== null}
        onClose={closeConfirmation}
        title={
          <Title order={4} component="span">
            {t("sqlViewModal.savedTitle")}
          </Title>
        }
        centered
        data-testid="view-saved-modal"
      >
        <Text mb="lg" c="var(--text-muted)">
          {canCreateView
            ? t("sqlViewModal.savedMessageCreated", { viewId })
            : t("sqlViewModal.savedMessageSubmitted", { viewId })}
        </Text>
        <FormFooter
          action={
            <Button
              onClick={() => {
                closeConfirmation();
                onNavigateToViews();
              }}
              data-testid="view-saved-navigate-button"
            >
              {t("sqlViewModal.editInModelViews")}
            </Button>
          }
        >
          <Button
            variant="default"
            onClick={closeConfirmation}
            data-testid="view-saved-close-button"
          >
            {t("sqlViewModal.close")}
          </Button>
        </FormFooter>
      </ModalLayout>
    </>
  );
}
