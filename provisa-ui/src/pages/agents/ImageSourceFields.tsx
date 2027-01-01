// Copyright (c) 2026 Kenneth Stott
// Canary: 21f0369d-e715-470e-aaca-843d5bd482d0
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2478: where an image result comes from: a chart Provisa draws of a named result of rows, by its
// columns, or a command the agent uses. Nothing about it is written in the instructions.

import { Autocomplete, Select } from "../../components/Select";
import { TextInput } from "@mantine/core";
import { useTranslation } from "react-i18next";
import type { AgentContract, AgentImageSource } from "../../api/agents";
import { FormField } from "../../components/form/FormLayout";
import { imageOf, resultsFor } from "./agentDraft";

export function ImageSourceFields({
  source,
  contract,
  commands,
  onChange,
}: {
  source: AgentImageSource;
  contract: AgentContract;
  commands: string[];
  onChange: (source: AgentImageSource) => void;
}) {
  const { t } = useTranslation();
  const { chart } = source;
  return (
    <>
      <FormField size="medium" help={t("agents.imageFromHelp")} docs="define-an-agent/#results">
        <Select
          label={t("agents.imageFrom")}
          data={[
            { value: "chart", label: t("agents.imageFromChart") },
            { value: "command", label: t("agents.imageFromCommand") },
          ]}
          value={chart ? "chart" : "command"}
          allowDeselect={false}
          onChange={(from) => onChange(imageOf(from === "chart" ? "chart" : "command", contract))}
          data-testid="agent-image-from"
        />
      </FormField>
      {chart ? (
        <>
          <FormField size="medium">
            <Select
              label={t("agents.imageResult")}
              data={resultsFor(contract, "rows")}
              value={chart.result}
              allowDeselect={false}
              onChange={(result) => onChange({ chart: { ...chart, result: result ?? "" } })}
              data-testid="agent-image-result"
            />
          </FormField>
          {(["category", "measure"] as const).map((column) => (
            <FormField size="medium" key={column}>
              <TextInput
                label={t(`agents.image_${column}`)}
                required
                value={chart[column]}
                onChange={(e) => onChange({ chart: { ...chart, [column]: e.currentTarget.value } })}
                data-testid={`agent-image-${column}`}
              />
            </FormField>
          ))}
        </>
      ) : (
        <FormField size="medium" hint={t("agents.imageCommandHint")}>
          <Autocomplete
            label={t("agents.imageCommand")}
            required
            data={commands}
            value={source.command ?? ""}
            onChange={(command) => onChange({ command })}
            data-testid="agent-image-command"
          />
        </FormField>
      )}
    </>
  );
}
