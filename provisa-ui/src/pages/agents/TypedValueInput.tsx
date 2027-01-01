// Copyright (c) 2026 Kenneth Stott
// Canary: 53c8c9b3-fea8-45ac-922c-48bf31ced4c9
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2465: one typed value of an agent, a setting or a value its question takes, as a field.

import { NumberInput, Switch, TextInput } from "@mantine/core";
import type { AgentValue, AgentValueType } from "../../api/agents";
import { FormChecks, FormField, FormLayout } from "../../components/form/FormLayout";
import { MultiSelect } from "../../components/MultiSelect";
import { Select } from "../../components/Select";
import { readable } from "./agentPage";

export function TypedValueInput({
  name,
  label = readable(name),
  type,
  options,
  value,
  onChange,
  onDone,
  saves,
  required = false,
  disabled = false,
}: {
  name: string;
  /** What the field is called: its name in a reader's words where nothing better is known. */
  label?: string;
  type: AgentValueType;
  options: string[];
  value: AgentValue;
  onChange: (value: AgentValue) => void;
  /** Told when a value that is typed is finished: its field is left, or Enter is pressed. */
  onDone?: () => void;
  /** Whether a change saves itself (an agent's own setting, REQ-2471 review 4): a switch or a
   * choice as it is made, a typed value when its field is left. Polly asks before either. */
  saves: boolean;
  required?: boolean;
  disabled?: boolean;
}) {
  const testId = `agent-value-${name}`;
  // Said on each control itself, which Polly reads (uiActions `changes`).
  const changes = saves ? "true" : "false";
  const typed = {
    label,
    required,
    disabled,
    size: "sm",
    "data-testid": testId,
    "data-changes": changes,
    onBlur: onDone,
    onKeyDown: (e: React.KeyboardEvent) => {
      if (e.key === "Enter") onDone?.();
    },
  } as const;
  if (type === "boolean")
    return (
      <FormLayout>
        <FormChecks>
          <FormField size="short">
            <Switch
              label={label}
              checked={value === true}
              disabled={disabled}
              onChange={(e) => onChange(e.currentTarget.checked)}
              data-testid={testId}
              data-changes={changes}
            />
          </FormField>
        </FormChecks>
      </FormLayout>
    );
  if (type === "number")
    return (
      <NumberInput
        {...typed}
        value={value as number | string}
        onChange={(v) => onChange(v === "" ? null : Number(v))}
      />
    );
  if (type === "choice")
    return (
      <Select
        label={label}
        required={required}
        disabled={disabled}
        data={options}
        value={value as string | null}
        allowDeselect={!required}
        onChange={onChange}
        data-testid={testId}
        data-changes={changes}
      />
    );
  if (type === "choices" || type === "domains")
    return (
      <MultiSelect
        label={label}
        options={options.map((o) => ({ id: o, label: o }))}
        value={(value ?? []) as string[]}
        onChange={onChange}
        data-changes={changes}
      />
    );
  return (
    <TextInput
      {...typed}
      type={type === "date" ? "date" : "text"}
      value={(value ?? "") as string}
      onChange={(e) => onChange(e.currentTarget.value)}
    />
  );
}
