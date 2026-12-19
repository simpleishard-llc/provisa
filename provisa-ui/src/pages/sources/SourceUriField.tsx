// Copyright (c) 2026 Kenneth Stott
// Canary: 5c2e9a74-1d6b-4f38-8a07-b3e4f6d91c25
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2400 (amended 2026-12-18, a single URI field): the one URI field of a connection-string
// source's create form. When it loses focus its URI is read into the detail fields, which stay
// editable, and the id is proposed from it unless the user has typed one. A URI that cannot be
// read whole is refused with what is wrong, and nothing of it is applied. A type with no standard
// URI shows none.

import { useRef, useState } from "react";
import { TextInput } from "@mantine/core";
import { useTranslation } from "react-i18next";
import { FormField } from "../../components/form/FormLayout";
import { hasSourceUri, parseSourceUri, sourceUriExample, type SourceUriRefusal } from "./sourceUri";
import type { SourceFormFieldsProps } from "./SourceFormFields";

type Props = Pick<
  SourceFormFieldsProps,
  "form" | "setForm" | "authFields" | "setAuthFields" | "setAuthType" | "takenSourceIds"
>;

export function SourceUriField({
  form,
  setForm,
  authFields,
  setAuthFields,
  setAuthType,
  takenSourceIds,
}: Props) {
  const { t } = useTranslation();
  const [uri, setUri] = useState("");
  const [refusal, setRefusal] = useState<SourceUriRefusal | null>(null);
  // The id this field last proposed: an id that is still it was not typed by the user.
  const proposed = useRef<string | null>(null);

  const read = () => {
    if (uri.trim() === "") {
      setRefusal(null);
      return;
    }
    const result = parseSourceUri(form.type, uri, takenSourceIds);
    if ("refused" in result) {
      setRefusal(result.refused);
      return;
    }
    setRefusal(null);
    const { patch } = result;
    const typed = form.id !== "" && form.id !== proposed.current;
    if (!typed) proposed.current = patch.id;
    setForm({ ...form, ...patch.form, id: typed ? form.id : patch.id });
    if (Object.keys(patch.authFields).length > 0) {
      setAuthFields({ ...authFields, ...patch.authFields });
    }
    if (patch.authType !== undefined) setAuthType(patch.authType);
  };

  if (!hasSourceUri(form.type)) return null;
  return (
    <FormField size="long" hint={t("sourceFormFields.uriHint")}>
      <TextInput
        label={t("sourceFormFields.uri")}
        value={uri}
        onChange={(e) => {
          setUri(e.currentTarget.value);
          setRefusal(null);
        }}
        onBlur={read}
        placeholder={sourceUriExample(form.type)}
        error={refusal ? t(`sourceFormFields.${refusal.key}`, refusal.values) : undefined}
        autoComplete="off"
        spellCheck={false}
        data-testid="source-uri-input"
      />
    </FormField>
  );
}
