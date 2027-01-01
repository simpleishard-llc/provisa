// Copyright (c) 2026 Kenneth Stott
// Canary: d3e7f291-6b14-4c22-8a59-1f93d205b7e8
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

import type {
  ActionArg,
  CommandHints,
  DatasetColumn,
  FreshnessContract,
  InlineField,
  LanguageBinding,
  TrackedFunction,
} from "../../api/actions";
import { NO_HINTS } from "./hints";
import type { TableMetadata } from "../../api/admin";

export const GRAPHQL_TYPES = [
  "String",
  "Int",
  "Float",
  "Boolean",
  "DateTime",
  "Date",
  "BigInt",
  "JSON",
];

export const EMPTY_ARG: ActionArg = { name: "", type: "String" };

/** REQ-2168: an argument's default as the form writes it: its text, empty for none. */
export function defaultText(arg: ActionArg): string {
  if (!("default" in arg)) return "";
  return typeof arg.default === "string" ? arg.default : JSON.stringify(arg.default);
}

/** REQ-2168: the argument with the default its text writes for its type; empty text, none. A
 *  number, boolean or JSON text that does not read as one is kept as written, and the server
 *  refuses it naming the argument. */
export function withDefaultText(arg: ActionArg, text: string): ActionArg {
  const { default: _old, ...rest } = arg;
  if (text === "") return rest;
  if (["String", "DateTime", "Date"].includes(arg.type)) return { ...rest, default: text };
  try {
    return { ...rest, default: JSON.parse(text) };
  } catch {
    return { ...rest, default: text };
  }
}
export const EMPTY_INLINE: InlineField = { name: "", type: "String" };

export type ActionType = "function" | "webhook";

export interface FormState {
  actionType: ActionType;
  name: string;
  sourceId: string;
  schemaName: string;
  functionName: string;
  returns: string;
  visibleTo: string[];
  domainId: string;
  description: string;
  arguments: ActionArg[];
  url: string;
  method: string;
  timeoutMs: number;
  inlineReturnType: InlineField[];
  kind: string;
  // REQ-1159: output is ALWAYS a dataset — either a registered table ("table") or an
  // authored IR-typed column list ("dataset"). The free-form JSON return schema is gone;
  // return_schema is derived from outputColumns (see deriveReturnSchema), never authored.
  returnSchemaMode: "table" | "dataset";
  // REQ-885: implementation kind + swappable binding (JSON keys per kind) + identity model.
  implKind: string;
  binding: Record<string, unknown>;
  materialize: boolean;
  // REQ-1924: each call is approved by the deployment's approval hook before it runs.
  requiresApproval: boolean;
  // REQ-1924, REQ-871: "schema.table" of the registered table the command writes; "" when unknown.
  writesTable: string;
  // REQ-1159: canonical IR-typed output dataset contract (returnSchema is its GraphQL projection).
  outputColumns: DatasetColumn[];
  // REQ-2168: the command's name per language; a language left out offers its own name.
  languageBindings: Record<string, LanguageBinding>;
  // REQ-1986: a registered source operation that reads rows is also exposed as a parameterized
  // table while this is on; null for a function with no table form, or one not yet registered
  // (registration sets it).
  exposedAsTable: boolean | null;
  // REQ-2478: what its author declares of it.
  hints: CommandHints;
  // REQ-858: the freshness contract it declares; null for none.
  freshnessContract: FreshnessContract | null;
  // REQ-1159 (amended 2026-11-27), REQ-1993: a "Code (entered)" command's Python, kept as the
  // entered code of the code source of the command's name, and its dependency lines.
  enteredCode: string;
  enteredDependencies: string;
}

// REQ-885: selectable implementation kinds for the function/command editor.
export const IMPL_KINDS = [
  { value: "source_procedure", label: "Source procedure" },
  // REQ-1924: a remote source's write operation, passed through as is. Chosen by picking a
  // remote source; its arguments and answer follow from the operation.
  { value: "source_operation", label: "Source operation" },
  { value: "script", label: "Script (local subprocess)" },
  { value: "http", label: "HTTP endpoint" },
  { value: "grpc", label: "gRPC service" },
  { value: "python", label: "Python (in-process)" },
  // REQ-1159 (amended 2026-11-27): Python written here, kept as entered code (REQ-1993) and run
  // sandboxed; its arguments and columns are the declared function's.
  { value: "code_entered", label: "Code (entered)" },
  // REQ-2001: a Provisa SQL statement, governed and run as the caller.
  { value: "statement", label: "Provisa SQL statement" },
  // REQ-2168: a function written as a SQL expression template, pushed down with the query.
  { value: "sql_expression", label: "SQL expression (function)" },
  // REQ-2131: a code source's @columns function, a batch column transform applied in a
  // projection. Chosen by picking a code source; its columns follow from the function.
  { value: "code_columns", label: "Column transform (code source)" },
  // REQ-1988: native SQL in a relational source's own dialect, run on the source in one
  // transaction. Offered with the relational sources it runs on (NATIVE_SQL_SOURCE_TYPES).
  { value: "source_query", label: "Native SQL (relational source)" },
];

// REQ-1988: the source types a native SQL command runs on (core/native_sql.DIALECTS).
export const NATIVE_SQL_SOURCE_TYPES: readonly string[] = ["postgresql"];

// A source_query command whose binding is a MongoDB pipeline is not native SQL.
export function isNativeSql(implKind: string, binding: Record<string, unknown>): boolean {
  return implKind === "source_query" && !("pipeline" in binding);
}

export const ARG_KINDS = [
  { value: "column_value", label: "column_value (scalar)" },
  { value: "table_ref", label: "table_ref (lazy)" },
  { value: "result_set", label: "result_set (materialized)" },
];

// REQ-1159/REQ-846: the canonical IR type vocabulary (provisa.core.ir_types) — the ONE type system a
// dataset contract speaks. GraphQL/SQL spellings are edge projections, never authored here.
export const IR_TYPES = [
  "smallint",
  "integer",
  "bigint",
  "text",
  "boolean",
  "float",
  "double",
  "numeric",
  "date",
  "timestamp",
  "timestamptz",
  "time",
  "uuid",
  "bytea",
  "json",
];

// REQ-1159: a dataset arg's argKind is a relation → it carries a column contract.
export const DATASET_ARG_KINDS = new Set(["table_ref", "result_set"]);
export const EMPTY_DATASET_COLUMN = { name: "", type: "text" };

export const EMPTY_FORM: FormState = {
  actionType: "function",
  name: "",
  sourceId: "",
  schemaName: "public",
  functionName: "",
  returns: "",
  visibleTo: [],
  domainId: "",
  description: "",
  arguments: [],
  url: "",
  method: "POST",
  timeoutMs: 5000,
  inlineReturnType: [],
  kind: "mutation",
  returnSchemaMode: "table",
  implKind: "source_procedure",
  binding: {},
  materialize: false,
  requiresApproval: false,
  writesTable: "",
  outputColumns: [],
  languageBindings: {},
  exposedAsTable: null,
  hints: NO_HINTS,
  freshnessContract: null,
  enteredCode: "",
  enteredDependencies: "",
};

// REQ-1159: IR type → JSON-schema scalar. return_schema is the GraphQL projection of the
// output dataset; it is DERIVED here, never authored. Mirrors the backend IR type vocabulary.
function irToJsonSchemaType(irType: string): string {
  switch (irType) {
    case "smallint":
    case "integer":
      return "integer";
    case "float":
    case "double":
    case "numeric":
      return "number";
    case "boolean":
      return "boolean";
    // bigint/text/date/timestamp/time/uuid/bytea/json all project to GraphQL String.
    default:
      return "string";
  }
}

// JSON-schema scalar → IR type. Only used to reverse-project a legacy command that carries a
// hand-authored return_schema but no output_columns, so editing it surfaces an IR-typed dataset.
function jsonSchemaTypeToIr(jsType: string): string {
  switch (jsType) {
    case "integer":
      return "integer";
    case "number":
      return "double";
    case "boolean":
      return "boolean";
    default:
      return "text";
  }
}

// REQ-1159: derive the GraphQL projection (return_schema) from the canonical output dataset.
export function deriveReturnSchema(outputColumns: DatasetColumn[]): Record<string, unknown> | null {
  const cols = outputColumns.filter((c) => c.name.trim() !== "");
  if (cols.length === 0) return null;
  const properties: Record<string, unknown> = {};
  // REQ-1159 (amended 2026-11-25): each column under the name consumers query it by, its alias.
  for (const c of cols) properties[c.alias || c.name] = { type: irToJsonSchemaType(c.type) };
  return { type: "array", items: { type: "object", properties } };
}

// REQ-2001: an empty list declares that the command returns nothing, so the save refuses one beside
// the registered table it returns: that command declares no columns (null).
export function declaredOutput(
  form: Pick<FormState, "returnSchemaMode" | "returns" | "outputColumns">,
): DatasetColumn[] | null {
  const columns = form.outputColumns.filter((c) => c.name.trim() !== "");
  const returnsTable = form.returnSchemaMode === "table" && form.returns !== "";
  return returnsTable && columns.length === 0 ? null : columns;
}

// Reverse-project a legacy return_schema into IR-typed dataset columns (edit-time only).
export function columnsFromReturnSchema(
  schema: Record<string, unknown> | null | undefined,
): DatasetColumn[] {
  if (!schema) return [];
  const top = (schema as { type?: string }).type ?? "object";
  const props =
    top === "array"
      ? ((schema as { items?: { properties?: Record<string, { type?: string }> } }).items
          ?.properties ?? {})
      : ((schema as { properties?: Record<string, { type?: string }> }).properties ?? {});
  return Object.entries(props).map(([name, v]) => ({
    name,
    type: jsonSchemaTypeToIr(v?.type ?? "string"),
  }));
}

// REQ-1924: the schema a remote source's write operations are offered and registered under, per
// source type. A source of one of these types offers operations to pick, not functions to name.
export const OPERATION_SCHEMA: Record<string, string> = {
  openapi: "openapi",
  graphql_remote: "graphql",
  grpc_remote: "grpc_remote",
  dbt: "dbt", // REQ-2228
};

// REQ-2230: a Snowflake source also offers operations on its schema's Dynamic Tables and Tasks,
// among its routines. One picked is called as it is, so like any operation it declares no shape.
const SNOWFLAKE_OPERATION =
  /^(refresh_dynamic_table|suspend_dynamic_table|resume_dynamic_table|execute_task|suspend_task|resume_task)\./;

export function isSnowflakeOperation(sourceType: string | undefined, functionName: string) {
  return sourceType === "snowflake" && SNOWFLAKE_OPERATION.test(functionName);
}

// REQ-2275: everything a Spark source offers as a command is an operation: a procedure, or a
// maintenance statement of one table. Its kind, arguments and answer are the cluster's.
export function isSparkOperation(sourceType: string | undefined, functionName: string) {
  return sourceType === "spark" && functionName !== "";
}

// REQ-2131: the schema a code source's @columns functions are offered and registered under.
// A code source offers functions to pick, registered as column transforms.
export const CODE_SCHEMA: Record<string, string> = { node: "code", python: "code" };

// REQ-1159 (amended 2026-11-27): the form's "Code (entered)" implementation. Saved, it is a code
// source of the command's name holding the code as entered code (REQ-1993) and the command
// registered on it as its declared @query or @command (code_command, REQ-2226).
export const CODE_ENTERED = "code_entered";
// The registered command's implementation kind and schema (codesource/commands.py).
export const CODE_COMMAND = "code_command";
export const CODE_COMMAND_SCHEMA = "code";
// The language entered code is written in from the command form.
export const ENTERED_CODE_TYPE = "python";

/** The entered code a code source's mapping holds, or null when it holds code of another kind. */
export function enteredCodeOf(
  mappingJson: string | null | undefined,
): { source: string; dependencies: string[] } | null {
  if (!mappingJson) return null;
  const { code } = JSON.parse(mappingJson) as {
    code: { kind: string; source: string; dependencies?: string[] };
  };
  if (code.kind !== "entered") return null;
  // A mapping with no dependency list has none (codesource/entered.dependencies_of).
  return { source: code.source, dependencies: code.dependencies ?? [] };
}

/** REQ-1159 (amended 2026-11-27): each argument with its kind: a value, or a relation (a table
 *  reference its service reads, or a result set it is given). An argument that names no kind is
 *  a value: column_value is the kind's declared default (REQ-885, models.FunctionArgument). */
export const argumentsText = (list: readonly ActionArg[], t: (key: string) => string) =>
  list.length > 0
    ? list
        .map(
          (a) =>
            `${a.name}: ${a.type} (${t(`commandsPage.argKind.${a.argKind ?? "column_value"}`)})` +
            ("default" in a ? ` = ${JSON.stringify(a.default)}` : ""),
        )
        .join(", ")
    : null;

/** REQ-1159 (amended 2026-11-28): the shape of the dataset a command returns: the registered
 *  table it returns, or its own columns. */
export type ReturnShape =
  { table: string } | { columns: readonly { name: string; type: string }[] };

/** REQ-1159 (amended 2026-11-28): a command's return shape. Its own columns are its declared
 *  output columns (a code source's declared ones among them), else what its statement declares
 *  (REQ-2001), else its GraphQL return schema's. Null for a command that declares no columns:
 *  a VOID command, which returns no rows, or one whose output is undeclared. */
export function returnShapeOf(
  fn: Pick<TrackedFunction, "returns" | "outputColumns" | "contract" | "returnSchema">,
): ReturnShape | null {
  if (fn.returns) return { table: fn.returns };
  const own = [
    fn.outputColumns ?? [],
    fn.contract?.outputs ?? [],
    columnsFromReturnSchema(fn.returnSchema),
  ];
  const columns = own.find((c) => c.length > 0);
  return columns === undefined ? null : { columns };
}

/** The names a command's columns are read by, where it declares them: an output column's alias, else
 *  its name (REQ-2466: what its template may need). */
export function returnedColumns(fn: Parameters<typeof returnShapeOf>[0]): string[] {
  const shape = returnShapeOf({ ...fn, returns: "" });
  if (shape === null || "table" in shape) return [];
  return shape.columns
    .map((c: { name: string; alias?: string | null }) => c.alias || c.name)
    .filter((name) => name.trim() !== "");
}

/** REQ-1159 (amended 2026-11-28): a return shape as text: the table, or the column names, each
 *  with its type when ``typed``. */
export function returnShapeText(shape: ReturnShape, typed: boolean): string {
  if ("table" in shape) return shape.table;
  return shape.columns.map((c) => (typed ? `${c.name}: ${c.type}` : c.name)).join(", ");
}

/** REQ-1986 (amended 2026-12-08): whether the operation ``name`` the source offers is a read of
 *  it, registered only under its own name. */
export function isSourceRead(offered: TableMetadata[], name: string | null | undefined): boolean {
  return name != null && offered.some((f) => f.name === name && f.sourceRead === true);
}

/** REQ-205: the OUT and INOUT values of each routine ``name`` the source lists, one list per
 *  overload. Only a database source's listing has them: any other entry gives none. */
function listedOutputs(offered: TableMetadata[], name: string): DatasetColumn[][] {
  return offered
    .filter((f) => f.name === name)
    .map((f) => (f.outputs ?? []).map((o) => ({ name: o.name, type: o.type })));
}

/** The columns the routine ``name`` fills in: its OUT and INOUT values. None for a name with
 *  overloads, which the form cannot tell apart. */
function routineColumns(offered: TableMetadata[], name: string): DatasetColumn[] {
  const listed = listedOutputs(offered, name);
  return listed.length === 1 ? listed[0] : [];
}

/** Whether ``columns`` are ``filled`` as the routine filled them in, nothing set on any since. */
function asFilled(columns: DatasetColumn[], filled: DatasetColumn[]): boolean {
  return (
    filled.length > 0 &&
    columns.length === filled.length &&
    columns.every(
      (c, i) =>
        c.name === filled[i].name &&
        c.type === filled[i].type &&
        !c.alias &&
        !c.description &&
        !c.visible_to?.length &&
        !c.masks?.length,
    )
  );
}

/** REQ-205: the form naming the routine ``name``. One the source lists with OUT or INOUT values
 *  fills them in as the command's columns, a column of the same name keeping its masks, grants,
 *  alias and description. Columns a routine filled in leave with it. */
export function withRoutine(form: FormState, offered: TableMetadata[], name: string): FormState {
  if (name === form.functionName) return form;
  const columns = routineColumns(offered, name);
  if (columns.length > 0) {
    const held = new Map(form.outputColumns.map((c) => [c.name, c]));
    return {
      ...form,
      functionName: name,
      returnSchemaMode: "dataset",
      returns: "",
      outputColumns: columns.map((c) => ({ ...held.get(c.name), ...c })),
    };
  }
  const left = asFilled(form.outputColumns, routineColumns(offered, form.functionName));
  return { ...form, functionName: name, outputColumns: left ? [] : form.outputColumns };
}

/** The columns the routine the form names fills in; none for another kind of command. */
export function filledColumns(form: FormState, offered: TableMetadata[]): DatasetColumn[] {
  return form.implKind === "source_procedure" ? routineColumns(offered, form.functionName) : [];
}

/** The form returning a registered table, or columns of its own. REQ-205: the columns a routine
 *  filled in are not a table's, so they leave with its choice and come back without it. */
export function withReturnMode(
  form: FormState,
  offered: TableMetadata[],
  returnSchemaMode: FormState["returnSchemaMode"],
): FormState {
  const filled = filledColumns(form, offered);
  let outputColumns = form.outputColumns;
  if (returnSchemaMode === "dataset" && outputColumns.length === 0) outputColumns = filled;
  if (returnSchemaMode === "table" && asFilled(outputColumns, filled)) outputColumns = [];
  return { ...form, returnSchemaMode, returns: "", outputColumns };
}

/** REQ-205: whether the command, saved as the form is, answers nothing though the routine it calls
 *  has values to answer: it would be declared with no columns (REQ-2001). */
export function dropsItsAnswer(form: FormState, offered: TableMetadata[]): boolean {
  return (
    form.actionType === "function" &&
    form.implKind === "source_procedure" &&
    declaredOutput(form)?.length === 0 &&
    listedOutputs(offered, form.functionName).some((outputs) => outputs.length > 0)
  );
}
