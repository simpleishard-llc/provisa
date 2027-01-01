// Copyright (c) 2026 Kenneth Stott
// Canary: 32666e5b-915d-4c69-8521-45be3d0cf874
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2377 (A MISSING RELATIONSHIP IS OFFERED): where a statement lacks only relationships to have a
// GraphQL form, the dialog offers to create them in the form that adds one, filled in, and converts
// the statement again once they are made.

import { beforeEach, describe, expect, it, vi } from "vitest";
import { fireEvent, screen, waitFor } from "@testing-library/react";
import { render } from "../../../test-utils/render";
import type { MissingRelationship, SqlConversion } from "../../../api/admin";
import { ConvertToApiModal } from "../ConvertToApiModal";

const MOCKS = vi.hoisted(() => ({ convert: vi.fn(), upsert: vi.fn() }));
vi.mock("../../../context/AuthContext", () => ({ useAuth: () => ({ capabilities: [] }) }));
vi.mock("../../../api/admin", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../../../api/admin")>()),
  convertSql: MOCKS.convert,
}));
const column = (columnName: string) => ({ columnName, dataType: "integer", subtype: null });
const TABLES = {
  loading: false,
  tables: [
    { id: 1, domainId: "shelter", tableName: "pets", alias: null, columns: [column("id")] },
    {
      id: 2,
      domainId: "shelter",
      tableName: "visits_raw",
      alias: "visits",
      columns: [column("pet_id"), column("vet_id")],
    },
    { id: 3, domainId: "shelter", tableName: "vets", alias: null, columns: [column("id")] },
  ],
};
vi.mock("../../../hooks/useAdminQueries", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../../../hooks/useAdminQueries")>()),
  useTables: () => TABLES,
  useUpsertRelationship: () => ({ upsertRelationship: MOCKS.upsert, loading: false }),
}));
vi.mock("../../../components/requests/MaterializeRequestNotice", () => ({
  MaterializeRequestNotice: () => null,
}));

const PET: MissingRelationship = {
  source_table_id: 2,
  source_columns: ["pet_id"],
  target_table_id: 1,
  target_columns: ["id"],
  cardinality: "many-to-one",
};
const VET: MissingRelationship = {
  source_table_id: 2,
  source_columns: ["vet_id"],
  target_table_id: 3,
  target_columns: ["id"],
  cardinality: null,
};
const WHY = "no approved relationship joins the tables";

function answer(missing: MissingRelationship[], query: string | null = null): SqlConversion {
  const none = { query: null, clause: "JOIN visits", reason: WHY };
  const own = { query: null, clause: null, reason: "No IRI base is set." };
  return {
    graphql: query === null ? { ...none, missing } : { query, clause: null, reason: null, missing },
    rest: none,
    jsonapi: { ...none, first_page: null },
    grpc: none,
    mcp: none,
    cypher: own,
    sparql: own,
  };
}
const open = () => render(<ConvertToApiModal opened onClose={() => {}} sql="select 1" role="r" />);
const create = (surface = "graphql") => screen.findByTestId(`sql-convert-create-${surface}`);
const value = (testId: string) => (screen.getByTestId(testId) as HTMLInputElement).value;
const save = () => fireEvent.click(screen.getByTestId("rel-form-save"));
const SAVED = { success: true, message: "saved", code: null };
const REQUESTED = {
  success: true,
  message: "Queued as request #7.",
  code: "schema.relationship_request_queued",
  params: { id: 7, required: 2 },
};
const LOSES = {
  success: false,
  message: "loses tags",
  code: "tag.move_loses",
  params: { columns: [{ table: "visits", column: "pet_id", loses: ["pii"], gains: [] }] },
};

beforeEach(() => {
  MOCKS.convert.mockReset();
  MOCKS.upsert.mockReset();
});

describe("Create relationship in Convert to API", () => {
  it("is offered beside the reason a relationship answers, and nowhere else", async () => {
    MOCKS.convert.mockResolvedValue(answer([PET]));
    open();
    expect(await create()).toHaveTextContent("Create relationship");
    fireEvent.click(screen.getByTestId("sql-convert-tab-rest"));
    expect(await create("rest")).toBeInTheDocument();
    fireEvent.click(screen.getByTestId("sql-convert-tab-sparql"));
    await screen.findByTestId("sql-convert-none-sparql");
    expect(screen.queryByTestId("sql-convert-create-sparql")).toBeNull();
  });

  it("is not offered where something else is in the way", async () => {
    MOCKS.convert.mockResolvedValue(answer([]));
    open();
    await screen.findByTestId("sql-convert-none-graphql");
    expect(screen.queryByTestId("sql-convert-create-graphql")).toBeNull();
  });

  it("opens the form filled in, and converts again once it is saved", async () => {
    MOCKS.convert
      .mockResolvedValueOnce(answer([PET]))
      .mockResolvedValueOnce(answer([], "{ visits { kind } }"));
    MOCKS.upsert.mockResolvedValue(SAVED);
    open();
    fireEvent.click(await create());
    expect(value("rel-form-id")).toBe("visits-pet_id-to-pets");
    expect(value("rel-form-source-table")).toBe("visits");
    expect(value("rel-form-target-table")).toBe("pets");
    expect(screen.queryByTestId("rel-form-target-type")).toBeNull();
    expect(MOCKS.upsert).not.toHaveBeenCalled();
    save();
    expect(await screen.findByTestId("sql-convert-query-graphql")).toHaveTextContent(
      "{ visits { kind } }",
    );
    expect(MOCKS.upsert).toHaveBeenCalledTimes(1);
    expect(MOCKS.upsert.mock.calls[0]).toMatchObject([
      {
        id: "visits-pet_id-to-pets",
        sourceTableId: "visits",
        sourceColumn: "pet_id",
        targetTableId: "pets",
        targetColumn: "id",
        cardinality: "many-to-one",
      },
      true,
    ]);
    expect(MOCKS.convert).toHaveBeenCalledTimes(2);
  });

  it("leaves the cardinality to pick where no key settles it", async () => {
    MOCKS.convert.mockResolvedValue(answer([VET]));
    open();
    fireEvent.click(await create());
    expect(value("rel-form-cardinality")).toBe("");
    expect(screen.getByTestId("rel-form-save")).toBeDisabled();
    fireEvent.click(screen.getByTestId("rel-form-cardinality"));
    fireEvent.click(await screen.findByRole("option", { name: /one-to-many/i }));
    expect(screen.getByTestId("rel-form-save")).toBeEnabled();
  });

  it("creates two one after the other, then converts once", async () => {
    MOCKS.convert
      .mockResolvedValueOnce(answer([PET, { ...VET, cardinality: "many-to-one" }]))
      .mockResolvedValueOnce(answer([], "{ visits { kind } }"));
    MOCKS.upsert.mockResolvedValue(SAVED);
    open();
    const button = await create();
    expect(button).toHaveTextContent("Create 2 relationships");
    fireEvent.click(button);
    expect(screen.getByTestId("sql-convert-create-step")).toHaveTextContent("Relationship 1 of 2");
    save();
    await waitFor(() => expect(value("rel-form-id")).toBe("visits-vet_id-to-vets"));
    expect(MOCKS.convert).toHaveBeenCalledTimes(1);
    save();
    await screen.findByTestId("sql-convert-query-graphql");
    expect(MOCKS.upsert).toHaveBeenCalledTimes(2);
    expect(MOCKS.convert).toHaveBeenCalledTimes(2);
  });

  it("converts again when the second of two is cancelled", async () => {
    MOCKS.convert.mockResolvedValueOnce(answer([PET, VET])).mockResolvedValueOnce(answer([VET]));
    MOCKS.upsert.mockResolvedValue(SAVED);
    open();
    fireEvent.click(await create());
    save();
    await waitFor(() => expect(value("rel-form-id")).toBe("visits-vet_id-to-vets"));
    fireEvent.click(screen.getByRole("button", { name: /^Cancel/ }));
    await waitFor(() => expect(MOCKS.convert).toHaveBeenCalledTimes(2));
    expect(await create()).toHaveTextContent("Create relationship");
  });

  it("says a request was sent, offers it no more and does not convert again", async () => {
    MOCKS.convert.mockResolvedValue(answer([PET]));
    MOCKS.upsert.mockResolvedValue(REQUESTED);
    open();
    fireEvent.click(await create());
    save();
    expect(await screen.findByTestId("sql-convert-requested")).toHaveTextContent(/request #7/);
    expect(screen.getByTestId("sql-convert-none-graphql")).toHaveTextContent(WHY);
    expect(screen.queryByTestId("sql-convert-create-graphql")).toBeNull();
    expect(MOCKS.convert).toHaveBeenCalledTimes(1);
  });

  it("keeps the form and says why a save was refused", async () => {
    MOCKS.convert.mockResolvedValue(answer([PET]));
    MOCKS.upsert.mockResolvedValue({ success: false, message: "the id is taken", code: null });
    open();
    fireEvent.click(await create());
    fireEvent.change(screen.getByTestId("rel-form-id"), { target: { value: "mine" } });
    save();
    expect(await screen.findByTestId("form-problem")).toHaveTextContent("the id is taken");
    expect(value("rel-form-id")).toBe("mine");
    expect(MOCKS.convert).toHaveBeenCalledTimes(1);
  });

  it("asks what becomes of the tags a column would lose, then saves with the answer", async () => {
    MOCKS.convert
      .mockResolvedValueOnce(answer([PET]))
      .mockResolvedValueOnce(answer([], "{ visits { kind } }"));
    MOCKS.upsert.mockResolvedValueOnce(LOSES);
    open();
    fireEvent.click(await create());
    save();
    expect(await screen.findByTestId("glossary-tag-loss")).toHaveTextContent("visits.pet_id");
    fireEvent.click(screen.getByRole("button", { name: /^Cancel/ }));
    expect(value("rel-form-id")).toBe("visits-pet_id-to-pets");
    MOCKS.upsert.mockResolvedValueOnce(LOSES).mockResolvedValueOnce(SAVED);
    save();
    fireEvent.click(await screen.findByTestId("glossary-tag-loss-carry"));
    await screen.findByTestId("sql-convert-query-graphql");
    expect(MOCKS.upsert).toHaveBeenLastCalledWith(
      expect.objectContaining({ id: "visits-pet_id-to-pets", carryTags: true }),
      true,
    );
  });
});
