// Copyright (c) 2026 Kenneth Stott
// Canary: b6b56116-32ec-4d57-a351-df95eb004ec3
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

import { useTranslation } from "react-i18next";
import { FormField, ReadRow } from "../../components/form/FormLayout";
import { useFormRead } from "../../components/form/formRead";
import type { RequiredFieldProps } from "../../components/form/useRequiredFields";
import { MultiSelect } from "../../components/MultiSelect";
import { RestrictedToCell } from "../../components/RestrictedToCell";
import { RestrictedToInherited } from "../../components/RestrictedToInherited";
import { allInheritingRoles, type RoleNode } from "../../components/restrictedToRoles";
import { withChosen } from "./agentDraft";

/** Who may use the agent: read, the topmost roles, each opening to those inheriting from it; edited,
 *  the roles chosen and how many more those admit (REQ-2365, as every role list). */
export function RolesField({
  value,
  onChange,
  choices,
  roles,
  field,
}: {
  value: string[];
  onChange: (roles: string[]) => void;
  /** The ids that can be chosen, and the roles as they inherit. */
  choices: readonly string[];
  roles: readonly RoleNode[];
  /** What marks it when it is left empty; none where the form is read. */
  field?: RequiredFieldProps;
}) {
  const { t } = useTranslation();
  const read = useFormRead();
  if (read)
    return (
      <FormField size="medium" hint={t("agents.rolesHint")}>
        <ReadRow
          label={t("agents.roles")}
          value={
            <RestrictedToCell entries={value} roles={roles} testId="agent-roles" showDefault />
          }
        />
      </FormField>
    );
  return (
    <>
      <FormField
        size="medium"
        hint={t("agents.rolesHint")}
        help={t("agents.rolesHelp")}
        docs="define-an-agent/#name-domain-and-roles"
      >
        <MultiSelect
          label={t("agents.roles")}
          required
          {...field}
          // Empty is not "all" here: an agent is saved with a role chosen.
          placeholder=""
          options={withChosen(choices, value)}
          value={value}
          onChange={onChange}
        />
      </FormField>
      {allInheritingRoles(value, roles).length > 0 && (
        <FormField size="full">
          <RestrictedToInherited value={value} roles={roles} testId="agent-roles-inherited" />
        </FormField>
      )}
    </>
  );
}
