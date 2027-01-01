// Copyright (c) 2026 Kenneth Stott
// Canary: d3a60f58-94c7-4e1b-b2d8-6f07c5e9a134
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2371 (amended 2026-12-24, DISCOVERY SUGGESTS THE VIEW INTO THE CANONICAL MDM TABLE): an ended
// run's tables that look like an external MDM's crosswalk, each a line above its proposals; none is
// no line. Review opens the view that would translate the table into the canonical MDM crosswalk
// table: how each system's keys read, with a choice where they read more than one way, the SQL to
// edit, what it gives, and the systems it leaves out. The view is created only with counts of the
// SQL shown.

import { useEffect, useState } from "react";
import { useTranslation } from "react-i18next";
import { Alert, Button, Stack, Table, Text, TextInput } from "@mantine/core";
import {
  acceptMdmMapping,
  chooseMdmReadings,
  fetchMdmMappings,
  previewMdmMapping,
  type MdmFound,
  type MdmOption,
  type MdmPlace,
  type MdmPreview,
  type MdmSuggestion,
} from "../../api/admin";
import { useTables } from "../../hooks/useTableQueries";
import { notifySuccess } from "../../lib/notifySuccess";
import { useViewDomains } from "../../lib/viewDomains";
import { CodeEditorField } from "../CodeEditorField";
import { FormField, FormFooter, FormLayout } from "../form/FormLayout";
import { useRequiredFields } from "../form/useRequiredFields";
import { ListPager } from "../list/ListTable";
import { useListPage } from "../list/useListSortGroup";
import { ModalLayout } from "../modal/ModalLayout";
import { Select } from "../Select";

const errorText = (e: unknown) => (e instanceof Error ? e.message : String(e));

interface Accepted {
  view: string;
  queued: boolean;
}

export function MdmMapping({ runId }: { runId: number }) {
  const { t } = useTranslation();
  const domains = useViewDomains();
  // The selection by value: the set is made again on a render that changes nothing in it.
  const within = domains === null ? null : JSON.stringify([...domains].sort());
  const [found, setFound] = useState<MdmFound>({ suggestions: [], unread: [] });
  const [error, setError] = useState("");
  const [open, setOpen] = useState<number | null>(null);
  const [accepted, setAccepted] = useState<ReadonlyMap<number, Accepted>>(new Map());

  useEffect(() => {
    let current = true;
    fetchMdmMappings(runId, within === null ? null : new Set(JSON.parse(within) as string[]))
      .then((read) => {
        if (!current) return;
        setFound(read);
        setAccepted(new Map());
        setError("");
      })
      .catch((e: unknown) => {
        if (current) setError(errorText(e));
      });
    return () => {
      current = false;
    };
  }, [runId, within]);

  const reviewed = open === null ? null : found.suggestions[open];
  return (
    <>
      {error && (
        <Alert color="red" mb="md" style={{ flexShrink: 0 }} data-testid="mdm-mapping-error">
          {error}
        </Alert>
      )}
      {found.unread.length > 0 && (
        <Alert
          color="yellow"
          mb="md"
          style={{ flexShrink: 0 }}
          title={t("mdmMapping.unread")}
          data-testid="mdm-mapping-unread"
        >
          {found.unread.map((u) => (
            <Text key={u.table} fz="sm">
              {t("discoverDialog.unreadTable", u)}
            </Text>
          ))}
        </Alert>
      )}
      {found.suggestions.map((s, i) => {
        const done = accepted.get(i);
        const said = { table: s.table, entity: s.mapping.entity, view: done?.view };
        return (
          <Alert
            key={`${s.table}/${s.mapping.entity}`}
            color={done ? "gray" : "blue"}
            mb="md"
            style={{ flexShrink: 0 }}
            data-testid={`mdm-mapping-${i}`}
          >
            <Stack gap="xs" align="flex-start">
              <Text fz="sm">
                {done === undefined
                  ? t("mdmMapping.found", said)
                  : done.queued
                    ? t("mdmMapping.queued", said)
                    : t("mdmMapping.created", said)}
              </Text>
              {done === undefined && (
                <Button
                  variant="default"
                  size="compact-sm"
                  onClick={() => setOpen(i)}
                  data-testid={`mdm-mapping-review-${i}`}
                >
                  {t("mdmMapping.review")}
                </Button>
              )}
            </Stack>
          </Alert>
        );
      })}
      {open !== null && reviewed && (
        <MdmMappingDialog
          suggestion={reviewed}
          onClose={() => setOpen(null)}
          onAccepted={(view) => {
            setAccepted((held) => new Map(held).set(open, view));
            setOpen(null);
          }}
        />
      )}
    </>
  );
}

const keyText = (reads: MdmOption["reads"]) =>
  reads === null ? "" : reads.map(([column, value]) => `${column} = ${value}`).join(", ");

function MdmMappingDialog({
  suggestion,
  onClose,
  onAccepted,
}: {
  suggestion: MdmSuggestion;
  onClose: () => void;
  onAccepted: (view: Accepted) => void;
}) {
  const { t } = useTranslation();
  const { tables } = useTables({ inPage: true });
  const { mapping, places, checks } = suggestion;
  const entity = mapping.entity;
  const [name, setName] = useState(suggestion.name);
  // The reading each place stands by: the only one, or the one chosen; null: not chosen yet.
  const [picks, setPicks] = useState<(number | null)[]>(() =>
    places.map((p) => (p.options.length === 1 ? 0 : null)),
  );
  const [sql, setSql] = useState(suggestion.sql ?? "");
  // The counts shown and the SQL they are of.
  const [counted, setCounted] = useState<{ sql: string; preview: MdmPreview } | null>(
    suggestion.sql === null ? null : { sql: suggestion.sql, preview: suggestion.preview },
  );
  // The SQL as it was last written from the readings: anything else is the person's own.
  const [written, setWritten] = useState(suggestion.sql ?? "");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const required = useRequiredFields({ name, sql });

  const attempt = async (work: () => Promise<void>) => {
    setBusy(true);
    setError("");
    try {
      await work();
    } catch (e) {
      setError(errorText(e));
    } finally {
      setBusy(false);
    }
  };
  const pick = (place: number, option: number) => {
    const next = picks.map((held, i) => (i === place ? option : held));
    return attempt(async () => {
      const rules = places.flatMap((p, i) => {
        const at = next[i];
        return at === null ? [] : [p.options[at].rule];
      });
      const view = await chooseMdmReadings({ ...mapping, rules });
      setPicks(next);
      setSql(view.sql ?? "");
      setWritten(view.sql ?? "");
      setCounted(view.sql === null ? null : { sql: view.sql, preview: view.preview });
    });
  };
  const countAgain = () => {
    if (!required.validate(["sql"])) return undefined;
    return attempt(async () => setCounted({ sql, preview: await previewMdmMapping(entity, sql) }));
  };
  const create = () => {
    if (!required.validate()) return undefined;
    return attempt(async () => {
      const made = await acceptMdmMapping({
        name: name.trim(),
        domain_id: suggestion.domain_id,
        sql,
      });
      const queued = made.status === "queued";
      if (!queued) {
        notifySuccess(
          t("mdmMapping.created", { table: suggestion.table, entity, view: made.name }),
        );
      }
      onAccepted({ view: made.name, queued });
    });
  };

  const stale = counted === null || counted.sql !== sql;
  const undecided = picks.includes(null) && sql === written;
  return (
    <ModalLayout
      opened
      onClose={onClose}
      title={t("mdmMapping.title", { table: suggestion.table })}
      size="75rem"
      centered
      data-testid="mdm-mapping-dialog"
    >
      <Stack gap="md">
        <Text fz="sm">{t("mdmMapping.intro")}</Text>
        <Stack gap={2} data-testid="mdm-mapping-checks">
          <Text fz="sm">
            {t("mdmMapping.agree", { agreeing: checks.agreeing, compared: checks.compared })}
          </Text>
          {checks.pairs.map(([a, b, same], i) => (
            <Text key={i} fz="sm" c="dimmed">
              {same ? t("mdmMapping.pairSame", { a, b }) : t("mdmMapping.pairDiffers", { a, b })}
            </Text>
          ))}
        </Stack>
        <Readings places={places} picks={picks} busy={busy} onPick={pick} />
        <FormLayout>
          <FormField size="full">
            <CodeEditorField
              label={t("mdmMapping.sql")}
              value={sql}
              onChange={setSql}
              language="sql"
              tables={tables}
              data-testid="mdm-mapping-sql"
              {...required.field("sql")}
            />
          </FormField>
          {stale && sql !== "" && (
            <FormField size="full">
              <Text fz="sm" data-testid="mdm-mapping-stale">
                {t("mdmMapping.edited")}
              </Text>
            </FormField>
          )}
          {counted !== null && !stale && (
            <FormField size="full">
              <Gives preview={counted.preview} entity={entity} />
            </FormField>
          )}
          <FormField
            size="medium"
            hint={t("mdmMapping.nameHint", { domain: suggestion.domain_id })}
          >
            <TextInput
              label={t("mdmMapping.name")}
              value={name}
              onChange={(e) => setName(e.currentTarget.value)}
              data-testid="mdm-mapping-name"
              {...required.field("name")}
            />
          </FormField>
          <FormFooter
            action={
              <Button
                onClick={() => void create()}
                disabled={busy || stale || undecided}
                data-testid="mdm-mapping-create"
              >
                {t("mdmMapping.create")}
              </Button>
            }
            onCancel={onClose}
            problem={
              error && (
                <Alert color="red" data-testid="mdm-mapping-problem">
                  {error}
                </Alert>
              )
            }
          >
            {/* Counting reads the tables; it changes nothing. */}
            <Button
              variant="default"
              onClick={() => void countAgain()}
              disabled={busy || !stale}
              data-changes="false"
              data-testid="mdm-mapping-count"
            >
              {t("mdmMapping.countAgain")}
            </Button>
          </FormFooter>
        </FormLayout>
      </Stack>
    </ModalLayout>
  );
}

/** How each system's keys read, a row for each; one that reads more than one way is chosen here. */
function Readings({
  places,
  picks,
  busy,
  onPick,
}: {
  places: MdmPlace[];
  picks: (number | null)[];
  busy: boolean;
  onPick: (place: number, option: number) => Promise<void>;
}) {
  const { t } = useTranslation();
  const page = useListPage(places, "mdm-mapping-readings");
  const rowsOf = (p: MdmPlace) => {
    const said = p.where.map(([c, v]) => `${c} = ${v ?? t("mdmMapping.noValue")}`);
    if (p.prefix) {
      said.push(t("mdmMapping.startsWith", { column: p.column, prefix: p.prefix }));
    }
    return said.length > 0 ? said.join(", ") : t("mdmMapping.everyRow");
  };
  return (
    <Stack gap="xs">
      <Text fw={500}>{t("mdmMapping.readings")}</Text>
      {picks.includes(null) && <Text fz="sm">{t("mdmMapping.chooseHint")}</Text>}
      <Table data-testid="mdm-mapping-readings" style={{ overflowWrap: "anywhere" }}>
        <Table.Thead>
          <Table.Tr>
            <Table.Th>{t("mdmMapping.where")}</Table.Th>
            <Table.Th>{t("mdmMapping.example")}</Table.Th>
            <Table.Th>{t("mdmMapping.table")}</Table.Th>
            <Table.Th>{t("mdmMapping.readsAs")}</Table.Th>
            <Table.Th>{t("mdmMapping.foundOf")}</Table.Th>
          </Table.Tr>
        </Table.Thead>
        <Table.Tbody>
          {page.rows.map((p, n) => {
            const i = page.first + n;
            const at = picks[i];
            const option = at === null ? null : p.options[at];
            return (
              <Table.Tr key={i} data-testid={`mdm-mapping-place-${i}`}>
                <Table.Td>{rowsOf(p)}</Table.Td>
                <Table.Td>{p.example}</Table.Td>
                <Table.Td>
                  {p.options.length === 1 ? (
                    p.options[0].table
                  ) : (
                    <Select
                      data-changes="true"
                      aria-label={t("mdmMapping.choose")}
                      placeholder={t("mdmMapping.choose")}
                      data={p.options.map((o, nth) => ({
                        value: String(nth),
                        label: t("mdmMapping.optionLabel", {
                          table: o.table,
                          key: keyText(o.reads),
                          agree: o.agree,
                          compared: o.compared,
                        }),
                      }))}
                      value={at === null ? null : String(at)}
                      onChange={(v) => {
                        if (v !== null) void onPick(i, Number(v));
                      }}
                      allowDeselect={false}
                      disabled={busy}
                      data-testid={`mdm-mapping-pick-${i}`}
                    />
                  )}
                </Table.Td>
                <Table.Td>{option && keyText(option.reads)}</Table.Td>
                <Table.Td>
                  {option && t("mdmMapping.foundCount", { found: option.found, of: option.of })}
                </Table.Td>
              </Table.Tr>
            );
          })}
        </Table.Tbody>
      </Table>
      <ListPager state={page.state} />
    </Stack>
  );
}

/** What the view gives: each table's rows, those not applied with why, and what it leaves out. */
function Gives({ preview, entity }: { preview: MdmPreview; entity: string }) {
  const { t } = useTranslation();
  const page = useListPage(preview.lines, "mdm-mapping-lines");
  return (
    <Stack gap="xs" data-testid="mdm-mapping-gives">
      <Text fw={500}>{t("mdmMapping.gives")}</Text>
      <Table style={{ overflowWrap: "anywhere" }}>
        <Table.Thead>
          <Table.Tr>
            <Table.Th>{t("mdmMapping.table")}</Table.Th>
            <Table.Th>{t("mdmMapping.rows")}</Table.Th>
            <Table.Th>{t("mdmMapping.recordsFound")}</Table.Th>
            <Table.Th>{t("mdmMapping.notApplied")}</Table.Th>
          </Table.Tr>
        </Table.Thead>
        <Table.Tbody>
          {page.rows.map((line) => (
            <Table.Tr key={`${line.source}.${line.table}`}>
              <Table.Td>{`${line.source}.${line.table}`}</Table.Td>
              <Table.Td>{line.rows}</Table.Td>
              <Table.Td>{line.found}</Table.Td>
              <Table.Td>
                {line.refused.map((r) => (
                  <Text key={r.reason} fz="sm">
                    {t("mdmMapping.reasonRows", {
                      reason: t(`mdmMapping.reason.${r.reason}`),
                      rows: r.rows,
                      samples: r.samples.join(", "),
                    })}
                  </Text>
                ))}
              </Table.Td>
            </Table.Tr>
          ))}
        </Table.Tbody>
      </Table>
      <ListPager state={page.state} />
      {preview.uncovered.length > 0 && (
        <Stack gap={2} data-testid="mdm-mapping-uncovered">
          <Text fw={500}>{t("mdmMapping.uncovered", { entity })}</Text>
          {preview.uncovered.map((u) => (
            <Text key={u.location} fz="sm">
              {t("mdmMapping.uncoveredRow", {
                location: u.location === "" ? t("mdmMapping.noLocation") : u.location,
                rows: u.rows,
                samples: u.samples.join(", "),
              })}
            </Text>
          ))}
        </Stack>
      )}
      {preview.other_entities.length > 0 && (
        <Stack gap={2} data-testid="mdm-mapping-other-entities">
          <Text fw={500}>{t("mdmMapping.otherEntities")}</Text>
          {preview.other_entities.map((o) => (
            <Text key={o.entity} fz="sm">
              {t("mdmMapping.otherRow", {
                entity: o.entity ?? t("mdmMapping.noValue"),
                rows: o.rows,
              })}
            </Text>
          ))}
        </Stack>
      )}
    </Stack>
  );
}
