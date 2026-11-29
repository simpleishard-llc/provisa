// Copyright (c) 2026 Kenneth Stott
// Canary: f421e7f1-870e-475c-bbe1-9938199a2c82
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-1968: the one layout every form uses. Fields flow in a wrapping row and take as many columns
// as the container allows, so no form carries breakpoints of its own; the DOM order is the visual
// order and the keyboard order. The widths live in App.css (`.form-layout`, `.form-field--*`).

import {
  Children,
  cloneElement,
  createContext,
  createElement,
  isValidElement,
  useContext,
  useId,
  useLayoutEffect,
  type CSSProperties,
  type FormEventHandler,
  type HTMLAttributes,
  type ReactElement,
  type ReactNode,
} from "react";
import { Button, Divider, Text } from "@mantine/core";
import { CollapsibleItem, Collapsibles } from "../collapsible/Collapsible";
import { useTranslation } from "react-i18next";
import { createPortal } from "react-dom";
import { PanelActionsContext, PanelNoticeContext } from "../list/panelActions";
import { PanelHeadStyle } from "../list/PanelHeadStyle";
import { ModalEscapeContext, ModalFooterContext } from "../modal/modalFooter";
import {
  CANCEL_KEY_LABEL,
  PRIMARY_ATTR,
  SUBMIT_KEY_LABEL,
  useModalSubmitShortcut,
} from "../modal/modalKeys";
import { KeyHint } from "../modal/KeyHint";
import { DestructiveConfirmButton } from "./DestructiveConfirmButton";
import { useHelpNaming } from "./useHelpNaming";
import { CancelButton } from "./CancelButton";
import { SaveButton } from "./SaveButton";
import { usePendingPress } from "./usePendingPress";
import { FieldHelp } from "./FieldHelp";
import type { DocsTarget } from "../docsTarget";
import { readValue } from "./readValue";
import type { DetailField } from "../detail/DetailFields";
import {
  FormReadContext,
  FormSectionIdContext,
  FormSectionsContext,
  useFormRead,
  useFormSectionInView,
  type FormSectionsState,
} from "./formRead";

const FormLayoutContext = createContext(false);

/**
 * A form drawn read-only: the same form, so the read view lists exactly the fields the form has
 * for what it shows, under the same labels, in the same flow and at the same sizes as its edit
 * form (REQ-1968). Each field is its label above its value ("—" when empty, "Set" for a secret
 * that holds something) and its hint below; the notes and buttons around the fields are not
 * drawn, and the form's Save and Cancel are not offered.
 */
export function FormRead({
  children,
  derived = [],
  testId,
}: {
  children: ReactNode;
  /** Values the form does not set but the object has, read after its fields. */
  derived?: ReadValue[];
  testId?: string;
}) {
  return (
    <FormReadContext.Provider value={true}>
      <FormLayoutContext.Provider value={true}>
        <div className="form-layout form-read" data-testid={testId}>
          {children}
          {derived.map((f) => (
            <ReadRow
              key={f.label}
              label={f.label}
              value={f.value}
              testId={f.testId}
              size={f.size}
              hint={f.hint}
              hintTestId={f.hintTestId}
            />
          ))}
        </div>
      </FormLayoutContext.Provider>
    </FormReadContext.Provider>
  );
}

/** A value read beside a form's fields: its label, its value, and the field's size and hint. */
export type ReadValue = DetailField & {
  /** As wide as the field would be in the form; the enclosing field's size, else medium. */
  size?: FormFieldSize;
  /** A brief explanation of the value, shown below it, dimmed. */
  hint?: ReactNode;
  hintTestId?: string;
};

/** The size and hint of the field a read row is drawn for, when the row draws itself. */
const ReadCellContext = createContext<{ size: FormFieldSize; hint?: string }>({
  size: "medium",
});

/**
 * One field of a form read: its label above its value ("—" when empty) and its hint below, in a
 * cell of the field's size in the form's flow. A control that labels itself draws this when
 * `useFormRead()` says the form is read.
 */
export function ReadRow({
  label,
  value,
  testId,
  size,
  hint,
  hintTestId,
}: {
  label: ReactNode;
  value: ReactNode;
  testId?: string;
  size?: FormFieldSize;
  hint?: ReactNode;
  hintTestId?: string;
}) {
  const { t } = useTranslation();
  const cell = useContext(ReadCellContext);
  const shownHint = hint ?? cell.hint;
  return (
    <dl className={classes("form-field", `form-field--${size ?? cell.size}`)}>
      <Text component="dt" c="dimmed" fw={500} size="sm">
        {label}
      </Text>
      <Text component="dd" m={0} size="sm" data-testid={testId}>
        {value === null || value === undefined || value === "" ? t("detailFields.empty") : value}
      </Text>
      {shownHint !== undefined && (
        <Text component="dd" className="form-read__hint" size="xs" data-testid={hintTestId}>
          {shownHint}
        </Text>
      )}
    </dl>
  );
}

/** A field read: its control's label above the value the control holds, at the field's size. */
function ReadField({
  size,
  hint,
  children,
}: {
  size: FormFieldSize;
  hint?: string;
  children: ReactNode;
}) {
  const { t } = useTranslation();
  const only = Children.toArray(children);
  const control = only.length === 1 ? only[0] : null;
  const props = isValidElement<Explainable>(control) ? control.props : null;
  const label = props ? (props.label ?? props["aria-label"]) : undefined;
  // A rule that names the fields after it heads them.
  if (isValidElement(control) && control.type === Divider && label !== undefined) {
    return (
      <div role="heading" aria-level={4} className="form-read__heading">
        {label}
      </div>
    );
  }
  // A field whose child is no labelled control (a control that reads itself, or a section of
  // further fields) reads as those; a row drawn for this field takes its size and its hint, and
  // a field inside it its own.
  return (
    <ReadCellContext.Provider value={{ size, hint }}>
      {!isValidElement(control) || label === undefined ? (
        children
      ) : (
        <ReadRow label={label} value={readValue(control, t)} />
      )}
    </ReadCellContext.Provider>
  );
}

function useInsideFormLayout(component: string): void {
  if (!useContext(FormLayoutContext)) {
    throw new Error(`<${component}> must be rendered inside a <FormLayout> (REQ-1968)`);
  }
}

function classes(...names: (string | undefined)[]): string {
  return names.filter(Boolean).join(" ");
}

type LayoutElementProps = Omit<HTMLAttributes<HTMLElement>, "onSubmit"> & {
  onSubmit?: FormEventHandler<HTMLFormElement>;
};

export function FormLayout({
  component = "div",
  className,
  children,
  ...rest
}: LayoutElementProps & { component?: "div" | "form" | "fieldset" }) {
  if (useFormRead()) return <>{children}</>;
  return (
    <FormLayoutContext.Provider value={true}>
      {createElement(
        component,
        { ...rest, className: classes("form-layout", className) },
        children,
      )}
    </FormLayoutContext.Provider>
  );
}

/**
 * short: numbers, ports, durations, switches, short choices. medium: names, hosts. long: addresses,
 * paths, one-line descriptions. full: multi-line text, editors, tables and sections only.
 */
export type FormFieldSize = "short" | "medium" | "long" | "full";

/**
 * A label with its longer explanation: the text, the required mark right after the text, then a
 * (?) opened by hover, focus or touch. The one help glyph of every form.
 *
 * The control is NAMED by the text alone and DESCRIBED by the help: its owner points
 * `aria-labelledby` at `textId` and gives the help as its description, so the (?) inside the
 * label is not read as part of the name.
 */
/** The red mark of a required field, after its label text: what a Mantine input draws itself, for a
 *  label that is not Mantine's (a native select's, a label with help). */
export function RequiredMark() {
  return (
    <span className="form-required" aria-hidden>
      {" *"}
    </span>
  );
}

export function LabelWithHelp({
  label,
  help,
  docs,
  required = false,
  textId,
}: {
  label: ReactNode;
  help: string;
  /** The docs section that explains the field, linked at the end of the (?) card. */
  docs?: DocsTarget;
  required?: boolean;
  textId?: string;
}) {
  return (
    <span className="form-label">
      <span>
        <span id={textId}>{label}</span>
        {required && <RequiredMark />}
      </span>
      <FieldHelp text={help} docs={docs} />
    </span>
  );
}

type Explainable = {
  label?: ReactNode;
  description?: ReactNode;
  required?: boolean;
  withAsterisk?: boolean;
  "aria-label"?: string;
};

/**
 * One field of a form. `hint` is a brief explanation (one short sentence) shown BELOW the control;
 * `help` is a longer one, shown only behind a (?) immediately after the label. Nothing is ever
 * rendered between the label and the control, so the controls of a row share a baseline.
 */
export function FormField({
  size,
  hint,
  help,
  docs,
  section,
  afterLabel = false,
  className,
  style,
  children,
  ...rest
}: Omit<HTMLAttributes<HTMLDivElement>, "style"> & {
  size: FormFieldSize;
  /** An unlabelled control beside a labelled input in a `FieldGroup`: it starts level with the
   *  input's control, not with its label. */
  afterLabel?: boolean;
  hint?: string;
  help?: string;
  /** The docs section that explains the field: the (?) card ends with a link to it. */
  docs?: DocsTarget;
  style?: CSSProperties;
  /** The section of a sectioned form (`FormSections`) the field is in; its `FormSection`'s, else
   *  the form's first, when not given. */
  section?: string;
  children: ReactNode;
}) {
  useInsideFormLayout("FormField");
  const { textId, naming } = useHelpNaming(help);
  const inView = useFormSectionInView(section);
  const read = useFormRead();
  if (!inView) return null;
  // The fields inside a field (a fold of further fields) are in its section too.
  const within = (node: ReactNode) =>
    section ? (
      <FormSectionIdContext.Provider value={section}>{node}</FormSectionIdContext.Provider>
    ) : (
      node
    );
  if (read)
    return within(
      <ReadField size={size} hint={hint}>
        {children}
      </ReadField>,
    );
  let content = children;
  if (hint !== undefined || help !== undefined) {
    const only = Children.toArray(children);
    const control = only.length === 1 ? only[0] : null;
    if (!isValidElement<Explainable>(control)) {
      throw new Error(
        "<FormField hint|help> needs the field's control as its only child (REQ-1968)",
      );
    }
    content = cloneElement(control, {
      ...(hint !== undefined ? { description: hint } : {}),
      ...(help !== undefined
        ? {
            // The mark is drawn with the text, so it comes before the (?); a required control
            // keeps `required` and only stops drawing a second mark after the icon. Only a
            // required control draws one: a tick or a switch takes no `withAsterisk`, and given
            // one it lands on the DOM input as an unknown attribute.
            label: (
              <LabelWithHelp
                label={control.props.label}
                help={help}
                docs={docs}
                required={control.props.required === true}
                textId={textId}
              />
            ),
            // Only an input that draws the mark takes the prop: a Checkbox or Switch passes it on
            // to its DOM element, where React warns of an unknown attribute.
            ...(control.props.required === true ? { withAsterisk: false } : {}),
            // A control that states its own accessible name keeps it; the help is still its
            // description.
            ...(control.props["aria-label"] === undefined ? naming : { "aria-description": help }),
          }
        : {}),
    });
  }
  return within(
    <div
      {...rest}
      style={style}
      className={classes(
        "form-field",
        `form-field--${size}`,
        afterLabel ? "form-field--after-label" : undefined,
        className,
      )}
    >
      {content}
    </div>,
  );
}

/**
 * The ticks and switches of a form, together on a line of their own beneath the fields they
 * belong with. Each is its label and an optional (?); no paragraph sits beside a box.
 *
 * `column`: a checklist — one tick to a line, where the ticks ARE the form (a list of things to
 * accept or leave out) rather than a few settings beside its fields.
 */
export function FormChecks({
  column = false,
  children,
  ...rest
}: HTMLAttributes<HTMLDivElement> & { column?: boolean }) {
  useInsideFormLayout("FormChecks");
  if (useFormRead()) return <>{children}</>;
  return (
    <div
      {...rest}
      className={classes("form-checks", column ? "form-checks--column" : undefined, rest.className)}
    >
      {children}
    </div>
  );
}

/**
 * Fields that belong together (host and port, precision and scale): they wrap as one. With `row`
 * the group takes a line to itself: one entry of a list the form edits.
 */
export function FieldGroup({
  row = false,
  children,
  ...rest
}: HTMLAttributes<HTMLDivElement> & { row?: boolean }) {
  useInsideFormLayout("FieldGroup");
  if (useFormRead()) return <>{children}</>;
  return (
    <div
      {...rest}
      className={classes(
        "form-field-group",
        row ? "form-field-group--row" : undefined,
        rest.className,
      )}
    >
      {children}
    </div>
  );
}

/**
 * One entry of a list the form edits that takes more than one row (a column, then who sees it and
 * how it is masked): its rows kept together, and set apart from the next entry by a rule, so each
 * entry reads as one group. An entry of a single row is a `FieldGroup row` instead.
 */
export function FormEntry({ children, className, ...rest }: LayoutElementProps) {
  useInsideFormLayout("FormEntry");
  if (useFormRead()) return <>{children}</>;
  return (
    <FormLayout {...rest} className={classes("form-entry", className)}>
      {children}
    </FormLayout>
  );
}

/**
 * A form whose fields are in sections, one in view: a field shows when its section is ``active``.
 * A field names its section (`FormField section`), or is in a `FormSection`, or is in the form's
 * first, ``fallback``. ``onSections`` hears, after each render, the sections the form has for
 * what it shows (a section none of whose fields applies is not among them), so the tabs can hide
 * the others. The same in a form read (`FormRead`).
 */
export function FormSections({
  active,
  fallback,
  onSections,
  children,
}: {
  active: string;
  fallback: string;
  onSections: (sections: string[]) => void;
  children: ReactNode;
}) {
  const state: FormSectionsState = { active, fallback, seen: new Set<string>() };
  // The fields note their sections as they render, before this effect runs.
  useLayoutEffect(() => onSections([...state.seen]));
  return <FormSectionsContext.Provider value={state}>{children}</FormSectionsContext.Provider>;
}

/** Fields of one section of a `FormSections` form, shown while it is the section in view. */
export function FormSection({ id, children }: { id: string; children: ReactNode }) {
  const inView = useFormSectionInView(id);
  return (
    <FormSectionIdContext.Provider value={id}>
      {inView ? children : null}
    </FormSectionIdContext.Provider>
  );
}

/**
 * Fields folded away under headings until they are wanted (settings that all have defaults), as
 * the application's one collapsible (`Collapsibles`); ``id`` names the folds where they are, so
 * each opens as this viewer left it. Read, every fold is open: its heading heads its fields.
 */
export function FormFolds({ id, children }: { id: string; children: ReactNode }) {
  useInsideFormLayout("FormFolds");
  if (useFormRead()) return <>{children}</>;
  return (
    <Collapsibles id={id} testId={id}>
      {children}
    </Collapsibles>
  );
}

/** One fold of a `FormFolds`: its heading, an optional note under it, and its fields; closed
 *  until this viewer opens it, unless ``defaultOpen``. */
export function FormFold({
  value,
  title,
  note,
  defaultOpen = false,
  children,
}: {
  value: string;
  title: ReactNode;
  note?: ReactNode;
  defaultOpen?: boolean;
  children: ReactNode;
}) {
  if (useFormRead()) {
    return (
      <>
        <div role="heading" aria-level={4} className="form-read__heading">
          {title}
        </div>
        {children}
      </>
    );
  }
  return (
    <CollapsibleItem value={value} title={title} defaultOpen={defaultOpen}>
      {note && (
        <Text size="sm" c="dimmed" mb="sm">
          {note}
        </Text>
      )}
      <FormLayout>{children}</FormLayout>
    </CollapsibleItem>
  );
}
FormFold.collapsibleItem = true;
FormFold.defaultOpen = false;

/** The fields that name the object. They sit above the flow, in a section of their own. */
export function FormIdentifiers({ children, ...rest }: HTMLAttributes<HTMLElement>) {
  useInsideFormLayout("FormIdentifiers");
  const { t } = useTranslation();
  const headingId = useId();
  const read = useFormRead();
  // The fields that name the object are in the form's first section: not drawn in another.
  const inView = useFormSectionInView();
  if (!inView) return null;
  if (read) return <>{children}</>;
  return (
    <section
      {...rest}
      aria-labelledby={headingId}
      className={classes("form-identifiers", rest.className)}
    >
      <h3 id={headingId} className="form-identifiers__heading">
        {t("common.identity")}
      </h3>
      {children}
    </section>
  );
}

/** A dialog's own action as its primary button (REQ-2369): a Button takes the key hint and the
 *  mark; another element is wrapped, with the hint after it. */
function primaryAction(action: ReactNode, hint: string): ReactNode {
  if (!isValidElement(action)) return action;
  const props = action.props as { rightSection?: ReactNode };
  if (action.type === Button && props.rightSection === undefined) {
    return cloneElement(action as ReactElement<Record<string, unknown>>, {
      rightSection: <KeyHint keys={hint} />,
      [PRIMARY_ATTR]: true,
    });
  }
  return (
    <span {...{ [PRIMARY_ATTR]: true }} style={{ display: "contents" }}>
      {action}
      <KeyHint keys={hint} />
    </span>
  );
}

type ButtonExtras = { "data-testid"?: string; disabled?: boolean };

/**
 * A form's or dialog's action row: at the bottom, at the start of the line (left in a left-to-right
 * language, right in a right-to-left one). It owns the form's Save and Cancel, so every form has
 * the same two: the check and the word "Save", then the cross and the word "Cancel".
 *
 * From the press until the save settles Save shows a spinner in place of its icon and both buttons
 * are disabled. A form says it is saving in one of two ways: `onSave` returns the save's promise,
 * or the form passes `saving` (a form that submits through `<form onSubmit>` sets `submit`).
 * Other actions of the row go in as children, after the two. A form whose first action is not a
 * save (Generate, Run, Delete) passes it as `action`: it takes Save's place, before Cancel, and
 * keeps its own word.
 *
 * `panel`: the form is a detail panel's content, and these are the panel's actions while it is
 * open. In a panel (`SplitPane`) the same two buttons then sit in its pinned head beside the
 * name -- both without border or fill, as the head's other actions are -- in place of a row at the form's foot;
 * outside a panel a form that says `panel` keeps the row at its foot. One implementation, the
 * same test ids either way. `problem` is what the form has to say of a save that did not go
 * through: in a panel a line under its head, else a line above the row.
 *
 * `form`: the id of the <form> a `submit` Save belongs to. In a panel's head Save sits outside
 * the form's own element, where a submit button submits nothing; naming the form makes it that
 * form's submit wherever it sits, so the form's required-field checks and its onSubmit run.
 *
 * In a dialog (`ModalLayout`) the row is drawn in the dialog's fixed button bar, outside its
 * scrolling content (REQ-2277 rule 10); a `submit` Save there names its form with `form`.
 */
export function FormFooter({
  onSave,
  onCancel,
  submit = false,
  saving = false,
  saveProps,
  cancelProps,
  action,
  panel = false,
  problem,
  form,
  destructive = false,
  children,
  ...rest
}: HTMLAttributes<HTMLDivElement> & {
  action?: ReactNode;
  onSave?: () => unknown;
  onCancel?: () => void;
  submit?: boolean;
  saving?: boolean;
  saveProps?: ButtonExtras;
  cancelProps?: ButtonExtras;
  panel?: boolean;
  problem?: ReactNode;
  form?: string;
  /** In a dialog (REQ-2369): the primary action destroys something, so the submit shortcut goes to
   *  Cancel. A dialog whose `action` is a `DestructiveConfirmButton` is destructive without it. */
  destructive?: boolean;
}) {
  const { busy: pending, press: save } = usePendingPress(onSave);
  const head = useContext(PanelActionsContext);
  const notice = useContext(PanelNoticeContext);
  const bar = useContext(ModalFooterContext);
  const escCloses = useContext(ModalEscapeContext);
  useModalSubmitShortcut(bar, destructive);
  // A form read is not saved: it offers no Save or Cancel.
  if (useFormRead()) return null;
  const inHead = panel && head !== undefined;
  const busy = saving || pending;
  // REQ-2369: in a dialog the buttons show their keys. A destructive dialog's submit key is
  // Cancel's, so the primary shows none. Cancel shows Esc only while Esc closes the dialog.
  const inDialog = !inHead && bar !== undefined;
  const isDestructive =
    destructive || (isValidElement(action) && action.type === DestructiveConfirmButton);
  const submitHint = inDialog && !isDestructive ? SUBMIT_KEY_LABEL : undefined;
  const cancelKeys = [
    ...(escCloses ? [CANCEL_KEY_LABEL] : []),
    ...(isDestructive ? [SUBMIT_KEY_LABEL] : []),
  ];
  const cancelHint = inDialog && cancelKeys.length > 0 ? cancelKeys.join(" ") : undefined;
  const hasSave = onSave !== undefined || submit;
  const primary = hasSave || submitHint === undefined ? action : primaryAction(action, submitHint);
  // Save is the one Save (SaveButton) and Cancel the one Cancel (CancelButton): the filled Save and
  // the bordered Cancel at a foot and in a dialog; in a panel's head each takes the head's style.
  const said = problem ? (
    <div className="form-problem" role="alert" data-testid="form-problem">
      {problem}
    </div>
  ) : null;
  const buttons = (
    <>
      {(onSave !== undefined || submit) && (
        <SaveButton
          onClick={save}
          submit={submit}
          form={form}
          busy={busy}
          disabled={saveProps?.disabled === true}
          head={inHead}
          testId={saveProps?.["data-testid"]}
          hint={submitHint}
        />
      )}
      {primary}
      {onCancel !== undefined && (
        <CancelButton
          onClick={onCancel}
          disabled={busy || cancelProps?.disabled === true}
          head={inHead}
          testId={cancelProps?.["data-testid"]}
          hint={cancelHint}
        />
      )}
      {children}
    </>
  );
  if (inHead) {
    // The head is not mounted on the first pass; the actions appear with it on the next.
    return (
      <>
        {head !== null &&
          createPortal(
            <div
              {...rest}
              style={undefined}
              className={classes("form-footer", "form-footer--head", rest.className)}
            >
              <PanelHeadStyle>{buttons}</PanelHeadStyle>
            </div>,
            head,
          )}
        {said !== null && notice && createPortal(said, notice)}
      </>
    );
  }
  const row = (
    <div {...rest} className={classes("form-footer", rest.className)}>
      {said}
      {buttons}
    </div>
  );
  if (bar !== undefined) {
    // REQ-2277 rule 10: the bar is outside the form's element, where a submit button submits
    // nothing unless it names its form.
    if (submit && form === undefined) {
      throw new Error(
        "<FormFooter submit> in a <ModalLayout> needs `form`, the id of its <form> (REQ-2277)",
      );
    }
    // The bar is not mounted on the first pass; the row appears in it on the next.
    return bar === null ? null : createPortal(row, bar);
  }
  return row;
}
