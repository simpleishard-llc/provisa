// Copyright (c) 2026 Kenneth Stott
// Canary: af8d9e4a-cca1-4156-b3c8-75956b366c82
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// The new-term form of the Ontology page: an abstract term, empty or started from the term being
// duplicated.

import { useState } from "react";
import { useTranslation } from "react-i18next";
import { Alert, Button, Text, TextInput, Textarea } from "@mantine/core";
import { notifications } from "@mantine/notifications";
import { createGlossaryTerm, ENTERPRISE_DOMAIN } from "../../api/glossary";
import { useRequiredFields } from "../form/useRequiredFields";
import { DataMultiSelect as MultiSelect } from "../Select";
import { FormField, FormFooter, FormIdentifiers, FormLayout } from "../form/FormLayout";
import { ModalLayout } from "../modal/ModalLayout";

/** What the form opens holding. */
export interface NewTermSeed {
  name: string;
  definition: string;
  domains: string[];
}

export function NewTermDialog({
  from,
  domainOptions,
  domainsEnabled,
  onClose,
  onCreated,
}: {
  from: NewTermSeed;
  domainOptions: (string | { value: string; label: string })[];
  domainsEnabled: boolean;
  onClose: () => void;
  /** Resolves once the page shows the term created. */
  onCreated: (id: number) => Promise<void>;
}) {
  const { t } = useTranslation();
  const [name, setName] = useState(from.name);
  const [definition, setDefinition] = useState(from.definition);
  // REQ-1591: an abstract term holds no refs, so nothing derives its scope — the declaration is
  // the whole answer, and the server requires at least one domain in multi-domain mode.
  const [domains, setDomainsRaw] = useState<string[]>(from.domains);
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState("");
  // REQ-1968: the name, and a domain when domains are on, are checked when Create is pressed.
  const required = useRequiredFields({ name, ...(domainsEnabled ? { domains } : {}) });
  // REQ-1592: the enterprise scope is exclusive: picking it clears the rest, and picking a domain
  // clears it.
  const setDomains = (next: string[]) => {
    if (next.includes(ENTERPRISE_DOMAIN)) {
      setDomainsRaw(
        domains.includes(ENTERPRISE_DOMAIN)
          ? next.filter((d) => d !== ENTERPRISE_DOMAIN)
          : [ENTERPRISE_DOMAIN],
      );
      return;
    }
    setDomainsRaw(next);
  };

  const handleCreate = async () => {
    if (!required.validate()) return;
    setSaving(true);
    setError("");
    try {
      const { id } = await createGlossaryTerm({
        name: name.trim(),
        ...(definition.trim() ? { definition: definition.trim() } : {}),
        ...(domainsEnabled ? { domains } : {}),
      });
      notifications.show({
        color: "green",
        message: t("glossaryTab.created", { name: name.trim() }),
      });
      await onCreated(id);
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
    } finally {
      setSaving(false);
    }
  };

  return (
    <ModalLayout opened onClose={onClose} title={t("glossaryTab.newTermTitle")} size="lg">
      <FormLayout>
        <FormField size="full">
          <Text size="xs" c="dimmed">
            {t("glossaryTab.newTermHint")}
          </Text>
        </FormField>
        <FormIdentifiers>
          <FormField size="medium">
            <TextInput
              label={t("glossaryTab.nameLabel")}
              {...required.field("name")}
              value={name}
              onChange={(e) => setName(e.currentTarget.value)}
              data-testid="glossary-add-name-input"
            />
          </FormField>
        </FormIdentifiers>
        <FormField size="full">
          <Textarea
            label={t("glossaryTab.definitionLabel")}
            value={definition}
            onChange={(e) => setDefinition(e.currentTarget.value)}
            autosize
            minRows={3}
            data-testid="glossary-add-definition-input"
          />
        </FormField>
        {domainsEnabled && (
          <FormField size="long" docs="ontology/#concepts" help={t("glossaryTab.domainsHint")}>
            <MultiSelect
              label={t("glossaryTab.domainsLabel")}
              data={domainOptions}
              value={domains}
              onChange={setDomains}
              data-testid="glossary-add-domains-input"
              {...required.field("domains")}
            />
          </FormField>
        )}
        {error && (
          <FormField size="full">
            <Alert color="red" data-testid="glossary-add-error">
              {error}
            </Alert>
          </FormField>
        )}
        {/* Create keeps its word, first; Cancel follows. */}
        <FormFooter
          onCancel={onClose}
          action={
            <Button
              data-changes="true"
              onClick={() => void handleCreate()}
              loading={saving}
              data-testid="glossary-add-save-btn"
            >
              {t("glossaryTab.create")}
            </Button>
          }
        />
      </FormLayout>
    </ModalLayout>
  );
}
