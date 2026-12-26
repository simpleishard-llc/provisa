// Copyright (c) 2026 Kenneth Stott
// Canary: 415dd4e8-fe2a-4ca4-ad7f-5f60a4bcf090
//
// This source code is licensed under the Business Source License 1.1
// found in the LICENSE file in the root directory of this source tree.
//
// NOTICE: Use of this software for training artificial intelligence or
// machine learning models is strictly prohibited without explicit written
// permission from the copyright holder.

// REQ-2457 rule 4: a save refused because its secret was entered for another host is put to the user,
// naming the secret and both hosts, and sent again only on their yes.

import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { gql, type DocumentNode } from "@apollo/client";
import { ApolloProvider, useMutation } from "@apollo/client/react";
import { fireEvent, render, screen } from "../test-utils/render";
import { SecretHostConfirm } from "../components/SecretHostConfirm";
import { installAuthFetch } from "../lib/authFetch";
import { HOSTS_CONFIRMED_HEADER } from "../lib/secretHostConfirm";

const REFUSED = {
  code: "secrets.other_host",
  params: { uses: [{ name: "PG", saved_for: ["db.example.com"], used_for: ["other.example"] }] },
};
const agreed = encodeURIComponent(JSON.stringify([["PG", "other.example"]]));

let sent: Request[];
let answers: { status: number; body: unknown }[];

beforeEach(() => {
  sent = [];
  vi.spyOn(globalThis, "fetch").mockImplementation(async (url, init) => {
    sent.push(new Request(new URL(String(url), "http://localhost"), init as RequestInit));
    const { status, body } = answers.shift()!;
    return new Response(JSON.stringify(body), {
      status,
      headers: { "Content-Type": "application/json" },
    });
  });
  installAuthFetch();
});
afterEach(() => vi.restoreAllMocks());

const yes = async () => {
  const dialog = await screen.findByTestId("secret-host-confirm-yes");
  const shown = document.body.textContent;
  for (const named of ["PG", "db.example.com", "other.example"]) expect(shown).toContain(named);
  fireEvent.click(dialog);
};
const no = async () => {
  await screen.findByTestId("secret-host-confirm-yes");
  fireEvent.click(screen.getByRole("button", { name: /^Cancel/ }));
};
const header = (i: number) => sent[i].headers.get(HOSTS_CONFIRMED_HEADER);

describe("a REST register", () => {
  const post = () => fetch("/admin/dbt/register", { method: "POST", body: "{}" });

  it("is sent again with what the user agreed to", async () => {
    answers = [
      { status: 409, body: REFUSED },
      { status: 200, body: { ok: true } },
    ];
    render(<SecretHostConfirm />);
    const answer = post();
    await yes();
    expect((await answer).status).toBe(200);
    expect([header(0), header(1)]).toEqual([null, agreed]);
  });

  it("is not sent again on a no, and the refusal stands", async () => {
    answers = [{ status: 409, body: REFUSED }];
    render(<SecretHostConfirm />);
    const answer = post();
    await no();
    const res = await answer;
    expect(res.status).toBe(409);
    expect((await res.json()).code).toBe("secrets.other_host");
    expect(sent).toHaveLength(1);
  });

  it("is not confirmed where nothing can ask", async () => {
    answers = [{ status: 409, body: REFUSED }];
    expect((await post()).status).toBe(409);
    expect(sent).toHaveLength(1);
  });

  it("passes any other conflict on", async () => {
    answers = [{ status: 409, body: { code: "x.y" } }];
    render(<SecretHostConfirm />);
    expect((await post()).status).toBe(409);
  });
});

describe("a source save through GraphQL", () => {
  // As Polly may write it: without the code and params the refusal is read from.
  const CREATE = gql`
    mutation {
      createSource(input: { id: "s" }) {
        success
        message
      }
    }
  `;
  const result = (success: boolean, more: object = {}) => ({
    status: 200,
    body: {
      data: {
        createSource: {
          __typename: "MutationResult",
          success,
          message: "",
          code: null,
          params: null,
          ...more,
        },
      },
    },
  });

  type Saved = { createSource: { success: boolean } };

  /** A page that runs one mutation as the app's pages do, over the app's own links. */
  function Page({ mutation }: { mutation: DocumentNode }) {
    const [save, { data }] = useMutation<Saved>(mutation);
    const said = data && JSON.stringify(Object.values(data)[0].success);
    return (
      <>
        <button onClick={() => void save()}>go</button>
        {said !== undefined && <output data-testid="answer">{said}</output>}
      </>
    );
  }

  const run = async (mutation: DocumentNode) => {
    const { client } = await import("../apolloClient");
    render(
      <ApolloProvider client={client}>
        <SecretHostConfirm />
        <Page mutation={mutation} />
      </ApolloProvider>,
    );
    fireEvent.click(screen.getByText("go"));
  };

  it("is asked about whoever wrote the mutation, and sent again on a yes", async () => {
    answers = [result(false, REFUSED), result(true)];
    await run(CREATE);
    await yes();
    expect(await screen.findByTestId("answer")).toHaveTextContent("true");
    expect([header(0), header(1)]).toEqual([null, agreed]);
    expect(JSON.parse(await sent[0].text()).query).toMatch(/code\s+params/);
  });

  it("is not sent again on a no", async () => {
    answers = [result(false, REFUSED)];
    await run(CREATE);
    await no();
    expect(await screen.findByTestId("answer")).toHaveTextContent("false");
    expect(sent).toHaveLength(1);
  });

  it("asks nothing of a mutation that is not a source save", async () => {
    const deleted = { __typename: "MutationResult", success: true };
    answers = [{ status: 200, body: { data: { deleteSource: deleted } } }];
    await run(gql`
      mutation {
        deleteSource(id: "s") {
          success
        }
      }
    `);
    expect(await screen.findByTestId("answer")).toHaveTextContent("true");
    expect(JSON.parse(await sent[0].text()).query).not.toContain("params");
  });
});

describe("a code source", () => {
  const code = `code:rates@${"0123456789abcdef".repeat(4)}`;
  const TO_CODE = {
    code: "secrets.other_host",
    params: { uses: [{ name: "PG", saved_for: ["db.example.com"], used_for: [code] }] },
  };

  it("is asked about in words that say its code is given the value, and the yes names it", async () => {
    answers = [
      { status: 409, body: TO_CODE },
      { status: 200, body: { ok: true } },
    ];
    render(<SecretHostConfirm />);
    const answer = fetch("/admin/dbt/register", { method: "POST", body: "{}" });
    const use = await screen.findByTestId("secret-host-confirm-use");
    expect(use).toHaveTextContent("the code of source rates itself");
    expect(use).toHaveTextContent("wherever its code chooses");
    expect(use).not.toHaveTextContent(code);
    fireEvent.click(screen.getByTestId("secret-host-confirm-yes"));
    expect((await answer).status).toBe(200);
    expect(header(1)).toBe(encodeURIComponent(JSON.stringify([["PG", code]])));
  });
});
