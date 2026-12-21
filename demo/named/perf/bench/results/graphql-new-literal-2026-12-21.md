# A new value written in a GraphQL document's text, 2026-12-21 (REQ-1877, REQ-2404)

Asked for by the maintainer on 2026-12-14. Question: once plan-per-shape is on main, which path
answers a GraphQL document whose text holds a value the server has not seen, the compiled adapter
or Python, and why? What do requests a second and the share of requests that compile look like
now? The 2026-12-13 nested bench measured 36% to 38% of requests compiling.

## What was run

- Provisa and bench at aa7cbac074 (main at 3fa5a50a37, plus this branch's bench changes), against
  Hasura v2.51.9. Same PostgreSQL 16 and data: 265 zones and 2,964,624 trips (TLC, January 2024).
- One n2-standard-32 Spot VM (Intel Cascade Lake), set up as in
  [the nested comparison](nested-hasura-2026-12-13-after.md). PostgreSQL has 2 cores (4 threads),
  the product 2 cores (4 threads), and the load generator has cores of its own.
- `timing.sh --stages nested --parts lean --product hasura --nested-args '--limit-s 30'`. Audit and
  tracing off, unrestricted caller.
- The mix is the warm mix of every form, 4,096 drawn requests played in a loop. It ran once with
  values sent as variables and once with them written in the query's text. Zone ids, trip ids and
  dates are drawn from the data for each request, so in text the document changes from one request
  to the next. Each limit comes from a small set per size.
- Who answered each request is read from the server's workers (`serving.py`, `server_probe/`).
  A compile now records what was new about its document (`server_probe/sitecustomize.py`, `Seen`):
  the document itself, only the values written in its text, or only its variables' values.
- "Before" is the 2026-12-13 run (Provisa 31a6f93e82), on another VM of the same type. That
  product predates the adapter binding written values (c474ee13ae, 36138bf837, 2026-12-15) and
  plan-per-shape (1eab04d7df, 2026-12-18).

## Who answers a new value written in the text

The compiled adapter answers it when the value is compared with a column. Anywhere else, Python
answers the first request that carries it.

The adapter binds an Int, a String, or an ISO date, timestamp or UUID that the document compares
a column with under `where` (`eq`, `neq`, `gt`, `gte`, `lt`, `lte`) or gives as a `_by_pk`
argument. It finds the kept read by the document with those values blanked
(`rust/ops/http_graphql/src/written.rs`; `document` in `front.rs`) and binds each value as it
binds a variable. Which values it may bind is decided once, in Python, when the read is handed
over (`_compared` and `_Binding.of` in `provisa/api/http_graphql.py`): the document is compiled
again with two probe values in each such place, and a value is bound only when its probe changes
that one parameter and nothing else.

Every other value is part of the kept read's key by its text. That covers `limit`, `offset`, a
list under `_in`, a float, an integer past 32 bits, a string with a quote, backslash or control
character, a block string, a directive's argument, and a comparison with a column the compiler
decides at compile time (a virtual column). A new value of that kind misses. Python answers the
request and hands the adapter a read kept for that value, so the next request with it is the
adapter's.

When Python answers, it compiles only for a shape it has not kept (`provisa/api/generated_plan.py`).
It binds a new limit or comparison value into its kept plan without compiling. An ISO date written
in the text stays in Python's shape (`_value_of`), though, so a request with a new limit and new
dates is compiled, and its shape is proven with a second compile.

## Measured

The mix, Provisa:

| Values | Clients | Requests | Adapter | Python, kept plan | Compiled | Requests/s | p50 ms | Server CPU ms/request |
|---|---|---|---|---|---|---|---|---|
| variables | 1 | 2,575 | 2,575 | 0 | 0 | 304 | 0.40 | 0.62 |
| variables | 16 | 5,886 | 5,886 | 0 | 0 | 671 | 3.43 | 0.65 |
| variables | 64 | 6,292 | 6,292 | 0 | 0 | 695 | 32.9 | 0.65 |
| text | 1 | 2,538 | 2,538 | 0 | 0 | 300 | 0.43 | 0.61 |
| text | 16 | 5,901 | 5,900 | 0 | 1 | 672 | 3.52 | 0.67 |
| text | 64 | 6,363 | 6,363 | 0 | 0 | 701 | 35.5 | 0.67 |

The one compile with 16 clients was a `child_filter_10000` request with limit 10,000. The probe
recorded it as "new values written in the text of a known document", together with the proof
compile of its shape (zone 49, limit 10,001). Why it compiled is inferred from the code, not
measured: that limit had not been sent with those dates, and Python keeps the dates in its shape.

The restricted role (a row filter and a masked column on the child table), played in the smoke step
before the timed run with forms up to 100 rows, gave the same result: with values in the text,
the adapter answered all 2,659 requests at 1 client and all 7,385 at 16, with no compile.

Before and after. The two runs were on different VMs, and the mix with variables also got faster
between them (212 to 304 requests a second with 1 client, 487 to 671 with 16), so the comparison
is of text against variables within each run:

| Clients | Compiled in text, before | after | Text / variables, requests/s, before | after | Text - variables, server CPU ms/request, before | after |
|---|---|---|---|---|---|---|
| 1 | 332 of 873 (38%) | 0 of 2,538 | 0.49 | 0.99 | +5.61 | -0.01 |
| 16 | 1,215 of 3,359 (36%) | 1 of 5,901 | 0.78 | 1.00 | +8.22 | +0.02 |
| 64 | 1,056 of 3,879 (27%) | 0 of 6,363 | 0.88 | 1.01 | +7.28 | +0.01 |

Writing the values in the text cost up to half the requests a second on 2026-12-13, and 5.6 to
8.2 ms of server CPU a request. It now costs nothing that this run can tell apart. For context
only, the absolute figures with values in the text went from 103, 379 and 427 requests a second
to 300, 672 and 701, and from 6.32, 9.10 and 8.12 ms of server CPU a request to 0.61, 0.67 and
0.67.

The same mix against Hasura on the same VM, values in the text:

| Clients | Provisa requests/s | Hasura requests/s | Provisa p50 ms | Hasura p50 ms | Provisa server CPU ms/request | Hasura |
|---|---|---|---|---|---|---|
| 1 | 300 | 190 | 0.43 | 1.20 | 0.61 | 0.96 |
| 16 | 672 | 456 | 3.52 | 4.26 | 0.67 | 1.07 |
| 64 | 701 | 467 | 35.5 | 51.4 | 0.67 | 1.52 |

On 2026-12-13, Provisa's server used 4.8 to 6.8 times Hasura's CPU a request for this mix in text. Here it uses
less than Hasura at every client count. The mix's steps, as the bench wrote them, are in
[nested-hasura/2026-12-21-literals](nested-hasura/2026-12-21-literals/nested-lean-mix.json)
(`took_ms` left out). Every request's row count matched Hasura's.

## What must stay in the key

A value that decides the statement or its route must stay in the key; bound, it would let one
request's plan answer another's. A limit is one when a row ceiling reads it, or when it decides
whether a read may be cut past one batch (`_check_cut`), because the adapter sends the answer's
head before the last row is read. The limit of a nested list that is only ordered, of at most
1,000 rows, is another: REQ-2404 (amended 2026-12-14, A SMALL LIST LIMIT IS WRITTEN IN THE
STATEMENT) has the compiler write it into the statement so that PostgreSQL keeps one plan for it. So is a value the compiler folds into the statement: a
comparison with a virtual column, an enum's name, or an `@include` or `@skip` argument. The third
kind is a value the binder would hold in another form than the compiler does, such as a float, an
integer past 32 bits, or text it would have to unescape. Bound as sent, such a value could select
other rows than Python selects.

## Proposal

None for this workload. With values in the text, 1 request of 14,802 compiled and none was
answered by Python's kept plan. Python answers only the first request with an unseen value in a
place that stays in the key, and two changes would make even that request cheaper. The line
counts below are estimates from reading the code; nothing was built.

Python's plan per shape could take an ISO date or timestamp written in the text out of its shape,
as the adapter already does, so that a request with a new limit uses Python's kept plan instead of
compiling. That means dropping the `_ISO_DATE_RE` exclusion in `generated_plan._value_of` and
binding the value by the timestamp step `CompiledQuery.value_reads` already records: about 20
lines and their tests. A date compared with a column of no registered type must stay in the shape,
since the compiler writes it as a `TIMESTAMP` literal.

The adapter could also bind a root field's `limit` when no row ceiling reads it and the stated
bound fits one batch: about 60 lines in `_compared` and `_check_cut`, and one Rust slot kind. A
limit a ceiling reads must stay in the key, and so must a small nested list's limit, which is
written in the statement. Most limits in the mix are nested (`zone_trips`, `two_lists`,
`three_levels`, `child_filter`), so this change would reach little beyond `trip_zone` and
`zones_page`. The mix draws three limits a size, and after warm-up none reached Python, so this
run measured no gain from it.

## Not reproduced

In an earlier run of the same bench on another VM the same day, without a request limit,
`child_filter_1` with variables at 64 clients failed the part: 12 of 4,681 answers were 23 bytes
longer than the answer first checked for the same request (`answer of 255 bytes, the checked one
was 232`). The run on this page had no error at any step, `child_filter_1` at 64 clients included.
The answers' bodies were not kept, so the cause is not known.
