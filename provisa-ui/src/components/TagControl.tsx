// Copyright (c) 2026 Kenneth Stott
// Canary: 7e3a1c9f-52b8-4d6e-9a04-c1f8b3d7e246
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

import { useState } from "react";
import { useTranslation } from "react-i18next";
import {
  ActionIcon,
  Badge,
  Checkbox,
  Combobox,
  Group,
  Loader,
  MantineThemeProvider,
  Popover,
  Stack,
  Text,
  createTheme,
  type PopoverProps,
} from "@mantine/core";
import { notifications } from "@mantine/notifications";
import { Info, Pencil, Tag as TagIcon } from "lucide-react";
import type { MutationResult, Tag, TagAssignment, TagObjectType, TagTarget } from "../types/admin";
import { TAG_PARAM_SEPARATOR, baseTagId } from "../types/admin";
import {
  useAssignTag,
  useOfferedTags,
  useTagAssignments,
  useTagCitations,
  useTags,
  useTechnicalScope,
  useUnassignTag,
} from "../hooks/useTagQueries";
import { EntityLink } from "./EntityLink";
import { Tip, TipSurface } from "./Tip";
import { ColumnPiiForm } from "./ColumnPiiForm";
import { CitationSection } from "./TagCitations";
import { TagAssignmentForm, type TagAssignmentDraft } from "./TagAssignmentForm";
import { useScreenTags, type ScreenTag } from "../mcp/screenState";

// REQ-1377: one reusable tag-pill + tag-picker control shared by every taggable object surface
// (source, table, column, relationship, command; a data product, REQ-1634; a glossary term,
// REQ-2145; a row rule, a role, a metric, and a reference library document and each of its
// sections, REQ-2208).
// REQ-1375: each assignment may carry a reason and a planned-removal date;
// the tag's reasonPolicy/expiresPolicy drive whether each field is shown
// (not "hidden") and demanded ("required").
// REQ-2208: and the library places it cites -- all in one form (TagAssignmentForm), opened when a
// tag is picked and when its chip is, and saved by one assignTag call.
interface TagControlProps {
  objectType: TagObjectType;
  sourceId?: string;
  tableId?: number;
  columnName?: string;
  relationshipId?: string;
  commandName?: string;
  productId?: string;
  termId?: number;
  documentId?: number;
  /** A section: its heading, or its page when it has none. */
  sectionHeading?: string | null;
  sectionPage?: number | null;
  /** REQ-2208: the row rule, role or metric the tags are on. */
  rlsRuleId?: number;
  roleId?: string;
  metricName?: string;
  agentName?: string; // REQ-2465
  /** REQ-1375 (amended 2026-12-08): a domain's tags, or a table's domain, through which the table
   *  is technical while that domain is. */
  domainId?: string;
  readOnly?: boolean;
  /** Called after a tag is put on or taken off the object, for a surface that also reads them. */
  onChanged?: () => void;
  /** A column's: the glossary term it is pii through (REQ-2145), shown on its pii pill. */
  piiTerm?: string | null;
  /** REQ-2259: drawn as a detail panel's field: each tag's name links to the tag, its assignment's
   *  form opens from the mark beside it, and an object with no tag shows the field's empty mark. */
  asField?: boolean;
}

const DEPRECATED_TAG_ID = "deprecated";
const PII_TAG_ID = "pii";
const TECHNICAL_TAG_ID = "technical";

// REQ-2277: a dropdown stays on screen. Mantine's own floating-ui middlewares: flip to the side with
// room, shift along the edge, and size the dropdown to the space left (its maxHeight/maxWidth), so a
// long tag list or form scrolls inside rather than running off the window.
const FIT_VIEWPORT: PopoverProps["middlewares"] = { flip: true, shift: true, size: { padding: 8 } };
const FIT_VIEWPORT_DROPDOWN = { overflowY: "auto" } as const;

function pillColor(tag: Tag): string {
  if (tag.isSystem) return tag.id === DEPRECATED_TAG_ID ? "red" : "indigo";
  return "gray";
}

function isPastDate(isoDate: string): boolean {
  // ISO yyyy-mm-dd strings compare correctly lexicographically.
  return isoDate < new Date().toISOString().slice(0, 10);
}

/** The assignment form sits in a popover (a chip's, or the picker's), which closes on a mouse
 * press outside it. Its dropdowns -- a citation's document and section, a tag's parameter -- open
 * in place, not in a portal, so picking an option is a press inside and the form stays open with
 * what was picked (a pick in a portal closed the form and lost the citation). The popover itself is
 * bounded to the window and scrolls inside (REQ-2277), so a dropdown in place is positioned fixed:
 * the popover's overflow cannot clip it, and it flips to the side of the window with room (its list
 * is already height-capped and scrolls, so it needs no size middleware). */
const IN_POPOVER_FIT: PopoverProps["middlewares"] = { flip: true, shift: true };
const IN_POPOVER = createTheme({
  components: {
    Combobox: Combobox.extend({
      defaultProps: { withinPortal: false, floatingStrategy: "fixed", middlewares: IN_POPOVER_FIT },
    }),
  },
});

export function TagControl({
  objectType,
  sourceId,
  tableId,
  columnName,
  relationshipId,
  commandName,
  productId,
  termId,
  documentId,
  sectionHeading,
  sectionPage,
  rlsRuleId,
  roleId,
  metricName,
  agentName,
  domainId,
  readOnly,
  onChanged,
  piiTerm,
  asField,
}: TagControlProps) {
  const { t } = useTranslation();
  const { tags } = useTags();
  const { tagAssignments, loading: assignmentsLoading } = useTagAssignments();
  const { assignTag } = useAssignTag();
  const { unassignTag } = useUnassignTag();
  const { citeAssignment } = useTagCitations();
  // REQ-1375 (amended 2026-12-08, TECHNICAL DOMAINS): a table of a technical domain is technical by
  // membership, unless a person took technical off it.
  const { technicalScope } = useTechnicalScope(objectType === "table" && domainId !== undefined);
  const technicalVia =
    objectType === "table" &&
    domainId !== undefined &&
    technicalScope.domains.includes(domainId) &&
    !technicalScope.removedTableIds.includes(tableId as number)
      ? domainId
      : null;
  const inheritedTechnical = (tag: Tag) => tag.id === TECHNICAL_TAG_ID && technicalVia !== null;

  // Which tag's assignment form is open in the picker, and which chip's form is open.
  const [editingTagId, setEditingTagId] = useState<string | null>(null);
  const [openChip, setOpenChip] = useState<string | null>(null);
  // The picker asks the server which tags it offers on this object once it is first opened.
  const [pickerOpened, setPickerOpened] = useState(false);

  const matches = (a: TagAssignment): boolean => {
    if (a.objectType !== objectType) return false;
    switch (objectType) {
      case "source":
        return a.sourceId === sourceId;
      case "domain":
        return a.domainId === domainId;
      case "table":
        return a.tableId === tableId;
      case "column":
        return a.tableId === tableId && a.columnName === columnName;
      case "relationship":
        return a.relationshipId === relationshipId;
      case "command":
        return a.commandName === commandName;
      case "command_column": // REQ-1159: a command's output column
        return a.commandName === commandName && a.columnName === columnName;
      case "product":
        return a.productId === productId;
      case "term":
        return a.termId === termId;
      case "rls_rule":
        return a.rlsRuleId === rlsRuleId;
      case "role":
        return a.roleId === roleId;
      case "metric":
        return a.metricName === metricName;
      case "agent":
        return a.agentName === agentName;
      case "document":
        return a.documentId === documentId;
      case "section":
        return (
          a.documentId === documentId &&
          (a.sectionHeading ?? null) === (sectionHeading ?? null) &&
          (a.sectionPage ?? null) === (sectionPage ?? null)
        );
    }
  };

  const identifier = {
    source: sourceId,
    domain: domainId,
    table: tableId,
    column: `${tableId}-${columnName}`,
    relationship: relationshipId,
    command: commandName,
    command_column: `${commandName}-${columnName}`,
    product: productId,
    term: termId,
    rls_rule: rlsRuleId,
    role: roleId,
    metric: metricName,
    agent: agentName,
    document: documentId,
    section: `${documentId}-${sectionHeading ?? `p${sectionPage}`}`,
  }[objectType];

  // The object as the tags report keys it (kind:id, TagAssignment.object_key); null while a part of
  // it is not known yet, as for an object not yet saved.
  const known = (...parts: unknown[]) => parts.every((p) => p !== undefined && p !== null);
  const objectKey: string | null = {
    source: known(sourceId) ? `source:${sourceId}` : null,
    domain: known(domainId) ? `domain:${domainId}` : null,
    table: known(tableId) ? `table:${tableId}` : null,
    column: known(tableId, columnName) ? `column:${tableId}:${columnName}` : null,
    relationship: known(relationshipId) ? `relationship:${relationshipId}` : null,
    command: known(commandName) ? `command:${commandName}` : null,
    command_column: known(commandName, columnName)
      ? `command_column:${commandName}:${columnName}`
      : null,
    product: known(productId) ? `product:${productId}` : null,
    term: known(termId) ? `term:${termId}` : null,
    rls_rule: known(rlsRuleId) ? `rls_rule:${rlsRuleId}` : null,
    role: known(roleId) ? `role:${roleId}` : null,
    metric: known(metricName) ? `metric:${metricName}` : null,
    agent: known(agentName) ? `agent:${agentName}` : null,
    document: known(documentId) ? `document:${documentId}` : null,
    section: !known(documentId)
      ? null
      : known(sectionHeading)
        ? `section:${documentId}:heading:${sectionHeading}`
        : known(sectionPage)
          ? `section:${documentId}:page:${sectionPage}`
          : null,
  }[objectType];
  const controlTestId = `tag-control-${objectType}-${identifier}`;

  const objectAssignments = tagAssignments.filter(matches);
  // REQ-2145: pii on a column goes through its own flow -- on its term, or on the column alone.
  const columnPii = (tag: Tag) => objectType === "column" && tag.id === PII_TAG_ID;
  // REQ-1467: keyed by base id — an assignment's tagId carries its parameter ("entity:customer"),
  // and the registry tag it belongs to is the base. (base_tag_id, object) is unique server-side,
  // so one object never has two entries under one key.
  const assignmentByTagId = new Map(objectAssignments.map((a) => [baseTagId(a.tagId), a]));
  // A column pii through its term shows the tag as its own pills do, saying where it comes from.
  const assignedTags = tags.filter(
    (tag) =>
      assignmentByTagId.has(tag.id) ||
      (tag.id === PII_TAG_ID && !!piiTerm) ||
      inheritedTechnical(tag),
  );
  // Polly's read_screen: the object's tags as its chips show them, ids and flags only.
  const screenTags: ScreenTag[] = assignedTags.map((tag) => {
    const assignment = assignmentByTagId.get(tag.id);
    return {
      id: assignment ? assignment.tagId : tag.id,
      via: tag.derived ? "derived" : assignment ? "assigned" : "inherited",
      citationGap: !!assignment?.citationGap,
      needsReview: !!assignment?.needsReview,
      expired: !!assignment?.expiresOn && isPastDate(assignment.expiresOn),
    };
  });
  useScreenTags(
    objectKey === null
      ? null
      : {
          kind: objectType,
          key: objectKey,
          control: controlTestId,
          readOnly: !!readOnly,
          tags: screenTags,
        },
  );

  const buildTarget = (): TagTarget => ({
    objectType,
    sourceId: objectType === "source" ? sourceId : undefined,
    domainId: objectType === "domain" ? domainId : undefined,
    tableId: objectType === "table" || objectType === "column" ? tableId : undefined,
    columnName: objectType === "column" || objectType === "command_column" ? columnName : undefined,
    relationshipId: objectType === "relationship" ? relationshipId : undefined,
    commandName:
      objectType === "command" || objectType === "command_column" ? commandName : undefined,
    productId: objectType === "product" ? productId : undefined,
    termId: objectType === "term" ? termId : undefined,
    documentId: objectType === "document" || objectType === "section" ? documentId : undefined,
    sectionHeading: objectType === "section" ? sectionHeading : undefined,
    sectionPage: objectType === "section" ? sectionPage : undefined,
    rlsRuleId: objectType === "rls_rule" ? rlsRuleId : undefined,
    roleId: objectType === "role" ? roleId : undefined,
    metricName: objectType === "metric" ? metricName : undefined,
    agentName: objectType === "agent" ? agentName : undefined,
  });
  const buildInput = (tagId: string): TagAssignment => ({ tagId, ...buildTarget() });

  // REQ-2208: the tags the server offers on this object -- those that apply to its kind, are not
  // derived (REQ-1443: the server refuses a derived tag), and are offered in its domains, or for an
  // object in no domain in one its assigner acts in. assignTag refuses any other by the same rule;
  // the object's domains are the server's to know, so nothing of that is decided here.
  const { offered, loading: offeredLoading } = useOfferedTags(buildTarget(), pickerOpened);
  // A tag already on the object stays listed, checked, so it can be taken off: narrowing a tag's
  // domains removes no assignment.
  const applicableTags = offered
    ? tags.filter((tag) => offered.has(tag.id) || assignmentByTagId.has(tag.id))
    : [];

  const closeForm = () => setEditingTagId(null);
  const openForm = (tagId: string) => setEditingTagId(tagId);

  const handleUnassign = async (tagId: string) => {
    const result = await unassignTag(buildInput(tagId));
    if (!result.success) {
      notifications.show({ color: "red", message: result.message });
      return;
    }
    onChanged?.();
  };

  const handleCheck = (tag: Tag, checked: boolean) => {
    if (checked) {
      openForm(tag.id);
      return;
    }
    // pii through the column's term is taken off the term, or the column moved: the picker asks.
    if (columnPii(tag) && piiTerm && !assignmentByTagId.has(tag.id)) {
      openForm(tag.id);
      return;
    }
    if (editingTagId === tag.id) closeForm();
    // REQ-1375: technical a table has through its domain is taken off the table; the removal sticks.
    if (assignmentByTagId.has(tag.id) || inheritedTechnical(tag)) void handleUnassign(tag.id);
  };

  // One call saves the whole form: the assignment's fields and the set of places it cites.
  const handleApply = async (tag: Tag, draft: TagAssignmentDraft): Promise<MutationResult> => {
    // REQ-1467: a `required` policy means the assignment names the parameter, never the bare tag —
    // the form's Save stays disabled until a value is picked, so it is set by here.
    const tagId =
      tag.paramPolicy === "required"
        ? `${tag.id}${TAG_PARAM_SEPARATOR}${draft.paramValue}`
        : tag.id;
    const result = await assignTag(
      { ...buildInput(tagId), reason: draft.reason || null, expiresOn: draft.expiresOn || null },
      draft.citations,
    );
    if (!result.success) {
      notifications.show({ color: "red", message: result.message });
      return result;
    }
    closeForm();
    setOpenChip(null);
    onChanged?.();
    return result;
  };

  const formFor = (
    tag: Tag,
    assignment: TagAssignment | undefined,
    read: boolean,
    close: () => void,
  ) => (
    <MantineThemeProvider theme={IN_POPOVER}>
      <TagAssignmentForm
        tag={tag}
        assignment={assignment}
        readOnly={read}
        onApply={(draft) => handleApply(tag, draft)}
        onConfirm={(c) => citeAssignment(buildInput(assignment?.tagId ?? tag.id), c)}
        onCancel={close}
      />
    </MantineThemeProvider>
  );

  return (
    <Group
      gap="0.25rem"
      wrap="wrap"
      display="inline-flex"
      data-testid={controlTestId}
      onClick={(e) => e.stopPropagation()}
    >
      {asField && assignedTags.length === 0 && !assignmentsLoading && t("detailFields.empty")}
      {assignedTags.map((tag) => {
        const assignment = assignmentByTagId.get(tag.id);
        const overdue =
          tag.id === DEPRECATED_TAG_ID &&
          !!assignment?.expiresOn &&
          isPastDate(assignment.expiresOn);
        const hint = (
          <Stack gap={0}>
            <Text size="xs">{tag.description}</Text>
            {assignment?.reason &&
              (tag.id === PII_TAG_ID && objectType === "column" ? (
                <Text size="xs">{t("tagControl.piiSetHere", { reason: assignment.reason })}</Text>
              ) : (
                <Text size="xs">{assignment.reason}</Text>
              ))}
            {tag.id === PII_TAG_ID && piiTerm && (
              <Text size="xs">{t("tagControl.piiViaTerm", { term: piiTerm })}</Text>
            )}
            {inheritedTechnical(tag) && !assignment && (
              <Text size="xs">{t("tagControl.technicalViaDomain", { domain: technicalVia })}</Text>
            )}
            {assignment?.expiresOn && (
              <Text size="xs">
                {t("tagControl.plannedRemoval", { date: assignment.expiresOn })}
              </Text>
            )}
            {tag.citations.map((c) => (
              <Text size="xs" key={`${c.documentId}-${c.sectionHeading}-${c.sectionPage}`}>
                {t("tagCitations.definedBy", { title: c.documentTitle })} ·{" "}
                <CitationSection c={c} />
              </Text>
            ))}
          </Stack>
        );
        // REQ-1467: the assignment's id carries the parameter ("entity:customer"); the registry id
        // alone would show every parameterized pill as the same word.
        const name = assignment ? assignment.tagId : tag.id;
        return (
          <Group key={tag.id} gap="0.15rem" wrap="nowrap" display="inline-flex">
            {asField && (
              <TipSurface content={hint}>
                <Badge
                  size="xs"
                  variant={overdue ? "filled" : "light"}
                  color={pillColor(tag)}
                  data-testid={`tag-pill-${tag.id}`}
                >
                  <EntityLink kind="tag" id={tag.id}>
                    {name}
                  </EntityLink>
                </Badge>
              </TipSurface>
            )}
            {/* The chip opens the assignment's form, filled: where the tag is defined, linked into
                the Library, then the assignment's reason, expiry and citations. A tag the
                object's registration derives, or pii a column has through its term, is no
                assignment of the object's own: its form is read. */}
            <Popover
              withinPortal
              position="bottom-start"
              shadow="md"
              width={480}
              middlewares={FIT_VIEWPORT}
              opened={openChip === tag.id}
              onChange={(opened) => setOpenChip(opened ? tag.id : null)}
            >
              <Popover.Target>
                {asField ? (
                  <Tip text={t("graphInspector.showDetails")} named>
                    <ActionIcon
                      variant="subtle"
                      size="xs"
                      aria-label={t("graphInspector.showDetails")}
                      onClick={() => setOpenChip(openChip === tag.id ? null : tag.id)}
                      data-testid={`tag-details-${tag.id}`}
                    >
                      <Info size={12} />
                    </ActionIcon>
                  </Tip>
                ) : (
                  <TipSurface content={hint}>
                    <Badge
                      size="xs"
                      variant={overdue ? "filled" : "light"}
                      color={pillColor(tag)}
                      component="button"
                      type="button"
                      style={{ cursor: "pointer" }}
                      onClick={() => setOpenChip(openChip === tag.id ? null : tag.id)}
                      data-testid={`tag-pill-${tag.id}`}
                    >
                      {name}
                    </Badge>
                  </TipSurface>
                )}
              </Popover.Target>
              <Popover.Dropdown style={FIT_VIEWPORT_DROPDOWN} onClick={(e) => e.stopPropagation()}>
                <div data-testid={`tag-detail-${tag.id}`}>
                  {formFor(tag, assignment, !!readOnly || tag.derived || !assignment, () =>
                    setOpenChip(null),
                  )}
                </div>
              </Popover.Dropdown>
            </Popover>
            {assignment?.citationGap && (
              <Tip text={t("tagCitations.gapHelp")}>
                <Badge size="xs" variant="light" color="yellow" data-testid={`tag-gap-${tag.id}`}>
                  {t("tagCitations.gap")}
                </Badge>
              </Tip>
            )}
            {assignment?.needsReview && (
              <Tip text={t("tagCitations.reviewHelp")}>
                <Badge
                  size="xs"
                  variant="light"
                  color="orange"
                  data-testid={`tag-review-${tag.id}`}
                >
                  {t("tagCitations.needsReview")}
                </Badge>
              </Tip>
            )}
          </Group>
        );
      })}
      {!readOnly && (
        <Popover
          withinPortal
          position="bottom-start"
          shadow="md"
          width={500}
          middlewares={FIT_VIEWPORT}
          onOpen={() => setPickerOpened(true)}
          // A tick whose form was not saved assigned nothing: it goes with the picker.
          onClose={closeForm}
        >
          <Popover.Target>
            <Tip text={t("tagControl.editTags")} named>
              <ActionIcon
                variant="subtle"
                size="xs"
                aria-label={t("tagControl.editTags")}
                data-testid="tag-picker-toggle"
              >
                <TagIcon size={12} />
              </ActionIcon>
            </Tip>
          </Popover.Target>
          <Popover.Dropdown style={FIT_VIEWPORT_DROPDOWN} onClick={(e) => e.stopPropagation()}>
            <Stack gap="0.35rem">
              {offered === null && offeredLoading && (
                <Loader size="xs" data-testid="tag-picker-loading" />
              )}
              {offered !== null && applicableTags.length === 0 && (
                <span style={{ fontSize: "0.8rem", color: "var(--text-muted)" }}>
                  {t("tagControl.noTags")}
                </span>
              )}
              {applicableTags.map((tag) => {
                const assignment = assignmentByTagId.get(tag.id);
                const isEditing = editingTagId === tag.id;
                const ownForm = (
                  <Stack gap="0.25rem" pl="1.5rem">
                    {formFor(tag, assignment, false, closeForm)}
                  </Stack>
                );
                return (
                  <Stack key={tag.id} gap="0.25rem">
                    <Group gap="0.25rem" wrap="nowrap">
                      <Checkbox
                        size="xs"
                        label={tag.id}
                        description={tag.description}
                        checked={
                          !!assignment ||
                          isEditing ||
                          (columnPii(tag) && !!piiTerm) ||
                          inheritedTechnical(tag)
                        }
                        onChange={(e) => handleCheck(tag, e.currentTarget.checked)}
                        data-testid={`tag-option-${tag.id}`}
                      />
                      {assignment && (
                        <Tip text={t("tagControl.editAssignment")} named>
                          <ActionIcon
                            variant="subtle"
                            size="xs"
                            aria-label={t("tagControl.editAssignment")}
                            onClick={() => openForm(tag.id)}
                            data-testid={`tag-edit-${tag.id}`}
                          >
                            <Pencil size={12} />
                          </ActionIcon>
                        </Tip>
                      )}
                    </Group>
                    {isEditing &&
                      (columnPii(tag) ? (
                        <Stack gap="0.25rem" pl="1.5rem">
                          <ColumnPiiForm
                            tableId={tableId as number}
                            columnName={columnName as string}
                            inherited={!!piiTerm && !assignment}
                            assign={assignTag}
                            unassign={unassignTag}
                            onDone={closeForm}
                            ownForm={ownForm}
                          />
                        </Stack>
                      ) : (
                        ownForm
                      ))}
                  </Stack>
                );
              })}
            </Stack>
          </Popover.Dropdown>
        </Popover>
      )}
    </Group>
  );
}
