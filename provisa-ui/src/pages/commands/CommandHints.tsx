// Copyright (c) 2026 Kenneth Stott
// Canary: 7ff164e6-1d69-485d-878e-097f7e6b9ec3
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2478: the hints of a command, function, webhook or agent: what its author declares, each yes,
// no or not declared, and what Provisa knows of it from its calls. They inform and grant nothing.

import { useTranslation } from "react-i18next";
import type { CommandHints } from "../../api/actions";
import { FormField } from "../../components/form/FormLayout";
import { Select } from "../../components/Select";
import { HINTS } from "./hints";

/** The hints its author declares. An agent's answers may always vary, so its form asks no
 *  `deterministic`. */
export function CommandHintFields({
  hints,
  onChange,
  agent = false,
}: {
  hints: CommandHints;
  onChange: (hints: CommandHints) => void;
  agent?: boolean;
}) {
  const { t } = useTranslation();
  const none = "none";
  return HINTS.filter((hint) => !(agent && hint === "deterministic")).map((hint) => (
    <FormField
      key={hint}
      size="short"
      help={t(`commandHints.${hint}Help`)}
      docs="define-an-agent/#hints"
    >
      <Select
        label={t(`commandHints.${hint}`)}
        data={[
          { value: none, label: t("commandHints.notDeclared") },
          { value: "true", label: t("commandsPage.yes") },
          { value: "false", label: t("commandsPage.no") },
        ]}
        value={hints[hint] == null ? none : String(hints[hint])}
        allowDeselect={false}
        onChange={(v) => onChange({ ...hints, [hint]: v === none ? null : v === "true" })}
        data-testid={`command-hint-${hint}`}
      />
    </FormField>
  ));
}
