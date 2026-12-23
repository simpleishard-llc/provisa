# Type fidelity: PostgreSQL types through Provisa, Hasura v2 CE and PostGraphile v5 (2026-12-22)

Requirement REQ-2396. Checks the HN draft's claim that every PostgreSQL type comes back exact through Provisa, including bigint above 2^53. Internal analysis: not for publication as is.

## What was run

- `tests/integration/test_bench_types_e2e.py`, which runs `demo/named/perf/bench/types_check.py` on every product, in CI: integration suite run 51192952860 (bench lane), branch `perf/hn-type-fidelity` at `2616c4298c` (main). 59 passed.
- PostgreSQL 16.16, session time zone America/New_York. Hasura `hasura/graphql-engine:v2.51.9`, PostGraphile 5.2.2, Provisa on the DuckDB engine with the perf config cut to the types tables (`types_check.provisa_config`).
- 649 values in 18 tables, each graded against PostgreSQL's output text: exact, changed (the returned value is shown), or refused (the error is shown).
- Apollo + Prisma is not in this run. `types_check.py` compares only the products that generate their API from the database; the Apollo baseline has no resolvers or Prisma models for the types tables.

## Answers

- **bigint above 2^53: confirmed on all three products.** `9007199254740993`, `9223372036854775807` and `-9223372036854775808` come back digit for digit as `int8`, inside `int8range`, `int8multirange` and `bigint[]` on Provisa and Hasura, and as `int8` and `a_int8` on PostGraphile (PostGraphile refuses the range, multirange and `ty_array` columns as queried; see below).
- **"Every PostgreSQL type comes back exact through Provisa": not true as stated.** Provisa: 573 exact, 62 changed, 14 refused of 649. Hasura: 600 exact, 49 changed, 0 refused. PostGraphile: 255 exact, 52 changed, 342 refused.

### Provisa: values that change the value itself

| column | case | PostgreSQL text | Provisa returned |
|---|---|---|---|
| `numeric` (no precision or scale in the model) | full_precision | `123456789012345678901234567890.123456789012345678901234567890` | `1.2345678901234568e+29` |
| `numeric` (no size) | huge | `99999999999999999999999999999999999999.9999` | `1e+38` |
| `numeric` (no size) | trailing_zero | `0.10` | `0.1` |
| `numeric` (no size) | tiny | `0.000000000000000000000000000001` | `1e-30` |
| `numeric` (no size) | neg_zero | `0.0` | `0` |
| `json` | duplicate_keys | `{"a":1,"a":2}` | `{"a": 2}` |
| `timestamptz[]` | edges | `{"2020-01-01 22:04:05.123456-05",infinity,-infinity,NULL}` | `["2020-01-02T03:04:05.123456", null, null, null]` |
| `timestamp[]` | edges | `{"2020-01-02 03:04:05.123456",infinity,NULL}` | `["2020-01-02T03:04:05.123456", null, null]` |
| `timestamptz[]` | dst | `{"2024-03-10 01:59:59.999999-05","2024-11-03 01:00:00-05"}` | `["2024-03-10T06:59:59.999999", "2024-11-03T06:00:00.000000"]` (UTC, offset dropped) |
| `timestamptz[]` (each) | first_and_null | `{"2020-01-01 22:04:05.123456-05",NULL}` | `["2020-01-02T03:04:05.123456", null]` (UTC, offset dropped) |

A `numeric` the model registers with a precision and scale (`numeric(20,5)`) is exact (REQ-1961); one registered with no size is read as a double, which the integration test asserts. In `timestamp[]` and `timestamptz[]`, `infinity` and `-infinity` come back as `null`, while the scalar `timestamp`, `timestamptz` and `date` columns keep them. Hasura returns `"infinity"` and `"-infinity"` in those arrays.

### Provisa: values refused

| column | error (cut) |
|---|---|
| `json[]`, `jsonb[]` (`c_json_arr`, `c_jsonb_arr`, `a_json`, `a_jsonb`), 11 values | `HTTP 422: postgres has no verified way to read a json[] column as JSON` |
| `pg_snapshot[]` (`a_pg_snapshot`), 3 values | `HTTP 422: json.value_refused: the value of 'aPgSnapshot' is typed JSON but its text is n…` |

Hasura returns `json[]` and `jsonb[]` as JSON lists.

### Provisa: changed in spelling only, same value

- `float4` `above_2_24` and `float8` `above_2_53`: `16777216` and `9007199254740992` for PostgreSQL's `1.6777216e+07` and `9.007199254740992e+15`, which Hasura returns as PostgreSQL writes them.
- `money`: `1234.56`, `-0.01`, `92233720368547758.07`, `0.00` for `$1,234.56` and the like (the number without the currency format). Hasura returns PostgreSQL's text, `$1,234.56`, so it is graded exact; PostGraphile returns the number, graded changed as Provisa's is.
- `timestamp`: ISO 8601 with a `T`. `timestamptz` (10 values) and the `bench_instant` domain: the same instant written in UTC (`+00:00`), where Hasura keeps the session offset (`-05:00`).
- `interval` (11 values): ISO 8601 durations, `"P1Y2M3DT4H5M6.123456S"` for `1 year 2 mons 3 days 04:05:06.123456`.
- `timetz` `utc`: `"00:00:00+00:00"` for `00:00:00+00`.
- `json` key order, spacing and `\u` escapes are normalized (`{"b": 1, "a": 2}`, `{"spaced": 1}`, `{"u": "é é 🙂"}`); Hasura does the same.
- Arrays with a non-default lower bound lose the bound (by design, REQ-2171); Hasura does the same.
- Composite arrays come back as JSON objects.

### Hasura v2 CE and PostGraphile v5

- Hasura changes no value beyond spelling except `json` `duplicate_keys` (`{"a": 2}`, as Provisa). It writes `int2vector` and `oidvector` as JSON lists, composites as JSON objects and keeps `infinity` in timestamp arrays.
- PostGraphile refuses 342 values. 129 are columns with no field in its schema and 65 are in tables with no query field (`ty_array` and others); the run does not say whether PostGraphile leaves them out or the harness misses its names. 108 are object-typed columns (ranges, intervals, points, composites) that the harness selects as scalars ("must have a selection of subfields"): a harness limit, not a type PostGraphile drops. 25 are `float4`, `float8` and their arrays, refused as a whole column because a NaN row fails the query: "Float cannot represent non numeric value: NaN". 15 are internal errors (`oid`, `date`, `oid[]`). `money` `max` comes back as `92233720368547760`, a loss of precision.

## Suggested wording for the draft

"bigint values above 2^53 come back exact through Provisa, as do 573 of the 649 PostgreSQL edge values in the bench (Hasura v2 CE: 600; PostGraphile v5: 255). The exceptions on Provisa: a `numeric` registered without precision and scale is read as a double, `json[]`, `jsonb[]` and `pg_snapshot[]` are refused, and `infinity` inside a timestamp array comes back as null."

The draft should not say every type comes back exact.

## The full report, as the run printed it



### Provisa

PostgreSQL 16.16 (Debian 16.16-1.pgdg13+1), session time zone America/New_York. Graded against PostgreSQL's text of each value.

#### Values by family

| table | exact | changed | refused | total |
|---|---:|---:|---:|---:|
| ty_integer | 24 | 0 | 0 | 24 |
| ty_number | 25 | 11 | 0 | 36 |
| ty_text | 22 | 0 | 0 | 22 |
| ty_binary | 13 | 0 | 0 | 13 |
| ty_datetime | 24 | 30 | 0 | 54 |
| ty_network | 17 | 0 | 0 | 17 |
| ty_json | 19 | 7 | 0 | 26 |
| ty_uuid_xml | 9 | 0 | 0 | 9 |
| ty_geometric | 18 | 0 | 0 | 18 |
| ty_textsearch | 12 | 0 | 0 | 12 |
| ty_range | 24 | 0 | 0 | 24 |
| ty_multirange | 14 | 0 | 0 | 14 |
| ty_system | 51 | 0 | 0 | 51 |
| ty_enum | 6 | 0 | 0 | 6 |
| ty_composite | 6 | 0 | 0 | 6 |
| ty_domain | 12 | 1 | 0 | 13 |
| ty_array | 40 | 7 | 5 | 52 |
| ty_array_each | 237 | 6 | 9 | 252 |
| **all** | **573** | **62** | **14** | **649** |

#### Every value

| table | column | type | case | PostgreSQL text | grade | returned or error |
|---|---|---|---|---|---|---|
| ty_integer | c_bool | bool | true | t | exact |  |
| ty_integer | c_bool | bool | false | f | exact |  |
| ty_integer | c_bool | bool | null | NULL | exact |  |
| ty_integer | c_int2 | int2 | max | 32767 | exact |  |
| ty_integer | c_int2 | int2 | min | -32768 | exact |  |
| ty_integer | c_int2 | int2 | zero | 0 | exact |  |
| ty_integer | c_int2 | int2 | null | NULL | exact |  |
| ty_integer | c_int4 | int4 | max | 2147483647 | exact |  |
| ty_integer | c_int4 | int4 | min | -2147483648 | exact |  |
| ty_integer | c_int4 | int4 | null | NULL | exact |  |
| ty_integer | c_int8 | int8 | above_2_53 | 9007199254740993 | exact |  |
| ty_integer | c_int8 | int8 | 2_53 | 9007199254740992 | exact |  |
| ty_integer | c_int8 | int8 | max | 9223372036854775807 | exact |  |
| ty_integer | c_int8 | int8 | min | -9223372036854775808 | exact |  |
| ty_integer | c_int8 | int8 | null | NULL | exact |  |
| ty_integer | c_oid | oid | max | 4294967295 | exact |  |
| ty_integer | c_oid | oid | zero | 0 | exact |  |
| ty_integer | c_oid | oid | null | NULL | exact |  |
| ty_integer | c_xid | xid | max | 4294967295 | exact |  |
| ty_integer | c_xid | xid | null | NULL | exact |  |
| ty_integer | c_xid8 | xid8 | max | 18446744073709551615 | exact |  |
| ty_integer | c_xid8 | xid8 | null | NULL | exact |  |
| ty_integer | c_cid | cid | max | 4294967295 | exact |  |
| ty_integer | c_cid | cid | null | NULL | exact |  |
| ty_number | c_float4 | float4 | nan | NaN | exact |  |
| ty_number | c_float4 | float4 | infinity | Infinity | exact |  |
| ty_number | c_float4 | float4 | neg_infinity | -Infinity | exact |  |
| ty_number | c_float4 | float4 | tenth | 0.1 | exact |  |
| ty_number | c_float4 | float4 | above_2_24 | 1.6777216e+07 | changed | 16777216 |
| ty_number | c_float4 | float4 | max | 3.4028235e+38 | exact |  |
| ty_number | c_float4 | float4 | denormal | 1e-45 | exact |  |
| ty_number | c_float4 | float4 | neg_zero | -0 | exact |  |
| ty_number | c_float4 | float4 | null | NULL | exact |  |
| ty_number | c_float8 | float8 | nan | NaN | exact |  |
| ty_number | c_float8 | float8 | infinity | Infinity | exact |  |
| ty_number | c_float8 | float8 | neg_infinity | -Infinity | exact |  |
| ty_number | c_float8 | float8 | tenth | 0.1 | exact |  |
| ty_number | c_float8 | float8 | sum_noise | 0.30000000000000004 | exact |  |
| ty_number | c_float8 | float8 | max | 1.7976931348623157e+308 | exact |  |
| ty_number | c_float8 | float8 | denormal | 5e-324 | exact |  |
| ty_number | c_float8 | float8 | neg_zero | -0 | exact |  |
| ty_number | c_float8 | float8 | above_2_53 | 9.007199254740992e+15 | changed | 9007199254740992 |
| ty_number | c_float8 | float8 | null | NULL | exact |  |
| ty_number | c_numeric | numeric | nan | NaN | exact |  |
| ty_number | c_numeric | numeric | infinity | Infinity | exact |  |
| ty_number | c_numeric | numeric | neg_infinity | -Infinity | exact |  |
| ty_number | c_numeric | numeric | full_precision | 123456789012345678901234567890.123456789012345678901234567890 | changed | 1.2345678901234568e+29 |
| ty_number | c_numeric | numeric | tiny | 0.000000000000000000000000000001 | changed | 1e-30 |
| ty_number | c_numeric | numeric | trailing_zero | 0.10 | changed | 0.1 |
| ty_number | c_numeric | numeric | neg_zero | 0.0 | changed | 0 |
| ty_number | c_numeric | numeric | huge | 99999999999999999999999999999999999999.9999 | changed | 1e+38 |
| ty_number | c_numeric | numeric | null | NULL | exact |  |
| ty_number | c_numeric_20_5 | numeric | scaled | 12345678901234.56789 | exact |  |
| ty_number | c_numeric_20_5 | numeric | neg_small | -0.00001 | exact |  |
| ty_number | c_numeric_20_5 | numeric | null | NULL | exact |  |
| ty_number | c_money | money | amount | $1,234.56 | changed | 1234.56 |
| ty_number | c_money | money | negative | -$0.01 | changed | -0.01 |
| ty_number | c_money | money | max | $92,233,720,368,547,758.07 | changed | 92233720368547758.07 |
| ty_number | c_money | money | zero | $0.00 | changed | 0.00 |
| ty_number | c_money | money | null | NULL | exact |  |
| ty_text | c_text | text | empty |  | exact |  |
| ty_text | c_text | text | padded |  lead and trail  | exact |  |
| ty_text | c_text | text | unicode | héllo ✓ 🙂 | exact |  |
| ty_text | c_text | text | control | line1⏎line2⇥tab | exact |  |
| ty_text | c_text | text | quote_backslash | "quoted" \\ back | exact |  |
| ty_text | c_text | text | null_word | NULL | exact |  |
| ty_text | c_text | text | long | abababababababababababababababababababababababababababababababababababababababababababababababababa… | exact |  |
| ty_text | c_text | text | null | NULL | exact |  |
| ty_text | c_varchar | varchar | plain | abc | exact |  |
| ty_text | c_varchar | varchar | empty |  | exact |  |
| ty_text | c_varchar | varchar | null | NULL | exact |  |
| ty_text | c_varchar_10 | varchar | full | exactly10! | exact |  |
| ty_text | c_varchar_10 | varchar | null | NULL | exact |  |
| ty_text | c_bpchar | bpchar | padded | ab    | exact |  |
| ty_text | c_bpchar | bpchar | full | abcde | exact |  |
| ty_text | c_bpchar | bpchar | null | NULL | exact |  |
| ty_text | c_char | char | letter | a | exact |  |
| ty_text | c_char | char | empty |  | exact |  |
| ty_text | c_char | char | null | NULL | exact |  |
| ty_text | c_name | name | catalog | pg_class | exact |  |
| ty_text | c_name | name | spaces | a name with spaces | exact |  |
| ty_text | c_name | name | null | NULL | exact |  |
| ty_binary | c_bytea | bytea | deadbeef | \\xdeadbeef | exact |  |
| ty_binary | c_bytea | bytea | empty | \\x | exact |  |
| ty_binary | c_bytea | bytea | nul_byte | \\x00 | exact |  |
| ty_binary | c_bytea | bytea | high_and_nul | \\x00ff00 | exact |  |
| ty_binary | c_bytea | bytea | long | \\xabababababababababababababababababababababababababababababababababababababababababababababababab… | exact |  |
| ty_binary | c_bytea | bytea | null | NULL | exact |  |
| ty_binary | c_bit | bit | pattern | 10101010 | exact |  |
| ty_binary | c_bit | bit | zero | 00000000 | exact |  |
| ty_binary | c_bit | bit | null | NULL | exact |  |
| ty_binary | c_varbit | varbit | short | 101 | exact |  |
| ty_binary | c_varbit | varbit | empty |  | exact |  |
| ty_binary | c_varbit | varbit | one | 1 | exact |  |
| ty_binary | c_varbit | varbit | null | NULL | exact |  |
| ty_datetime | c_date | date | leap_day | 2024-02-29 | exact |  |
| ty_datetime | c_date | date | infinity | infinity | exact |  |
| ty_datetime | c_date | date | neg_infinity | -infinity | exact |  |
| ty_datetime | c_date | date | year_1 | 0001-01-01 | exact |  |
| ty_datetime | c_date | date | bc | 0044-03-15 BC | exact |  |
| ty_datetime | c_date | date | min | 4713-01-01 BC | exact |  |
| ty_datetime | c_date | date | year_10000 | 10000-01-01 | exact |  |
| ty_datetime | c_date | date | max | 5874897-12-31 | exact |  |
| ty_datetime | c_date | date | null | NULL | exact |  |
| ty_datetime | c_time | time | midnight | 00:00:00 | exact |  |
| ty_datetime | c_time | time | microseconds | 12:34:56.123456 | exact |  |
| ty_datetime | c_time | time | last_microsecond | 23:59:59.999999 | exact |  |
| ty_datetime | c_time | time | end_of_day | 24:00:00 | exact |  |
| ty_datetime | c_time | time | null | NULL | exact |  |
| ty_datetime | c_timetz | timetz | offset_530 | 12:34:56.123456+05:30 | exact |  |
| ty_datetime | c_timetz | timetz | max_offset | 23:59:59.999999-15:59 | exact |  |
| ty_datetime | c_timetz | timetz | utc | 00:00:00+00 | changed | "00:00:00+00:00" |
| ty_datetime | c_timetz | timetz | null | NULL | exact |  |
| ty_datetime | c_timestamp | timestamp | microseconds | 2020-01-02 03:04:05.123456 | changed | "2020-01-02T03:04:05.123456" |
| ty_datetime | c_timestamp | timestamp | infinity | infinity | exact |  |
| ty_datetime | c_timestamp | timestamp | neg_infinity | -infinity | exact |  |
| ty_datetime | c_timestamp | timestamp | bc | 0044-03-15 12:00:00 BC | changed | "0044-03-15T12:00:00 BC" |
| ty_datetime | c_timestamp | timestamp | min | 4713-01-01 00:00:00 BC | changed | "4713-01-01T00:00:00 BC" |
| ty_datetime | c_timestamp | timestamp | year_10000 | 10000-01-01 00:00:00 | changed | "10000-01-01T00:00:00" |
| ty_datetime | c_timestamp | timestamp | max | 294276-12-31 23:59:59.999999 | changed | "294276-12-31T23:59:59.999999" |
| ty_datetime | c_timestamp | timestamp | dst_gap | 2024-03-10 02:30:00 | changed | "2024-03-10T02:30:00" |
| ty_datetime | c_timestamp | timestamp | dst_ambiguous | 2024-11-03 01:30:00 | changed | "2024-11-03T01:30:00" |
| ty_datetime | c_timestamp | timestamp | leap_day | 2024-02-29 23:59:59.999999 | changed | "2024-02-29T23:59:59.999999" |
| ty_datetime | c_timestamp | timestamp | null | NULL | exact |  |
| ty_datetime | c_timestamptz | timestamptz | microseconds | 2020-01-01 22:04:05.123456-05 | changed | "2020-01-02T03:04:05.123456+00:00" |
| ty_datetime | c_timestamptz | timestamptz | epoch | 1969-12-31 19:00:00-05 | changed | "1970-01-01T00:00:00+00:00" |
| ty_datetime | c_timestamptz | timestamptz | infinity | infinity | exact |  |
| ty_datetime | c_timestamptz | timestamptz | neg_infinity | -infinity | exact |  |
| ty_datetime | c_timestamptz | timestamptz | bc | 0044-03-15 07:03:58-04:56:02 BC | changed | "0044-03-15T12:00:00+00:00 BC" |
| ty_datetime | c_timestamptz | timestamptz | year_10000 | 10000-01-01 07:00:00-05 | changed | "10000-01-01T12:00:00+00:00" |
| ty_datetime | c_timestamptz | timestamptz | max | 294276-12-31 18:59:59.999999-05 | changed | "294276-12-31T23:59:59.999999+00:00" |
| ty_datetime | c_timestamptz | timestamptz | dst_spring_before | 2024-03-10 01:59:59.999999-05 | changed | "2024-03-10T06:59:59.999999+00:00" |
| ty_datetime | c_timestamptz | timestamptz | dst_spring_after | 2024-03-10 03:00:00-04 | changed | "2024-03-10T07:00:00+00:00" |
| ty_datetime | c_timestamptz | timestamptz | dst_fall_first_1_30 | 2024-11-03 01:30:00-04 | changed | "2024-11-03T05:30:00+00:00" |
| ty_datetime | c_timestamptz | timestamptz | dst_fall_second_1_30 | 2024-11-03 01:30:00-05 | changed | "2024-11-03T06:30:00+00:00" |
| ty_datetime | c_timestamptz | timestamptz | offset_530_input | 2020-06-15 02:30:00-04 | changed | "2020-06-15T06:30:00+00:00" |
| ty_datetime | c_timestamptz | timestamptz | null | NULL | exact |  |
| ty_datetime | c_interval | interval | composite | 1 year 2 mons 3 days 04:05:06.123456 | changed | "P1Y2M3DT4H5M6.123456S" |
| ty_datetime | c_interval | interval | negative | -1 days -02:00:00 | changed | "-P1DT2H" |
| ty_datetime | c_interval | interval | mixed_sign | 1 mon -1 days | changed | "P1M-1D" |
| ty_datetime | c_interval | interval | zero | 00:00:00 | changed | "PT0S" |
| ty_datetime | c_interval | interval | microsecond | 00:00:00.000001 | changed | "PT0.000001S" |
| ty_datetime | c_interval | interval | years | 178000000 years | changed | "P178000000Y" |
| ty_datetime | c_interval | interval | days | 2147483647 days | changed | "P2147483647D" |
| ty_datetime | c_interval | interval | iso8601 | 1 year 2 mons 3 days 04:05:06.5 | changed | "P1Y2M3DT4H5M6.5S" |
| ty_datetime | c_interval | interval | one_day | 1 day | changed | "P1D" |
| ty_datetime | c_interval | interval | one_hour | 01:00:00 | changed | "PT1H" |
| ty_datetime | c_interval | interval | two_days | 2 days | changed | "P2D" |
| ty_datetime | c_interval | interval | null | NULL | exact |  |
| ty_network | c_inet | inet | host_in_24 | 192.168.1.5/24 | exact |  |
| ty_network | c_inet | inet | loopback_v6 | ::1 | exact |  |
| ty_network | c_inet | inet | v6_net | 2001:db8::/32 | exact |  |
| ty_network | c_inet | inet | ten | 10.1.2.3 | exact |  |
| ty_network | c_inet | inet | mapped | ::ffff:1.2.3.4 | exact |  |
| ty_network | c_inet | inet | null | NULL | exact |  |
| ty_network | c_cidr | cidr | ten_8 | 10.0.0.0/8 | exact |  |
| ty_network | c_cidr | cidr | net_25 | 192.168.100.128/25 | exact |  |
| ty_network | c_cidr | cidr | v6_32 | 2001:db8::/32 | exact |  |
| ty_network | c_cidr | cidr | default_v6 | ::/0 | exact |  |
| ty_network | c_cidr | cidr | null | NULL | exact |  |
| ty_network | c_macaddr | macaddr | colons | 08:00:2b:01:02:03 | exact |  |
| ty_network | c_macaddr | macaddr | dashes | ff:ff:ff:ff:ff:ff | exact |  |
| ty_network | c_macaddr | macaddr | null | NULL | exact |  |
| ty_network | c_macaddr8 | macaddr8 | eight | 08:00:2b:01:02:03:04:05 | exact |  |
| ty_network | c_macaddr8 | macaddr8 | six_expanded | 08:00:2b:ff:fe:01:02:03 | exact |  |
| ty_network | c_macaddr8 | macaddr8 | null | NULL | exact |  |
| ty_json | c_json | json | key_order | {"b":1,"a":2} | changed | {"b": 1, "a": 2} |
| ty_json | c_json | json | duplicate_keys | {"a":1,"a":2} | changed | {"a": 2} |
| ty_json | c_json | json | nested_nulls | {"a":null,"b":{"c":null,"d":[null]}} | changed | {"a": null, "b": {"c": null, "d": [null]}} |
| ty_json | c_json | json | empty_array | [] | exact |  |
| ty_json | c_json | json | json_null | null | changed | null |
| ty_json | c_json | json | big_number | 12345678901234567890.12345678901234567890 | exact |  |
| ty_json | c_json | json | string | "string" | exact |  |
| ty_json | c_json | json | spaced |  { "spaced" : 1 }  | changed | {"spaced": 1} |
| ty_json | c_json | json | unicode | {"u":"é \\u00e9 \\ud83d\\ude42"} | changed | {"u": "é é 🙂"} |
| ty_json | c_json | json | null | NULL | exact |  |
| ty_json | c_jsonb | jsonb | key_order | {"a": 2, "bb": 1, "ccc": 3} | exact |  |
| ty_json | c_jsonb | jsonb | duplicate_keys | {"a": 2} | exact |  |
| ty_json | c_jsonb | jsonb | nested_nulls | {"a": null, "b": {"c": null, "d": [null]}} | exact |  |
| ty_json | c_jsonb | jsonb | empty_array | [] | exact |  |
| ty_json | c_jsonb | jsonb | json_null | null | changed | null |
| ty_json | c_jsonb | jsonb | big_number | 12345678901234567890.12345678901234567890 | exact |  |
| ty_json | c_jsonb | jsonb | true | true | exact |  |
| ty_json | c_jsonb | jsonb | deep | {"a": {"b": [1, 2, {"c": 3}]}} | exact |  |
| ty_json | c_jsonb | jsonb | pair | {"a": 1, "b": 2} | exact |  |
| ty_json | c_jsonb | jsonb | tag | {"k": "v"} | exact |  |
| ty_json | c_jsonb | jsonb | array_tags | ["x", "y"] | exact |  |
| ty_json | c_jsonb | jsonb | unicode | {"u": "é é 🙂"} | exact |  |
| ty_json | c_jsonb | jsonb | null | NULL | exact |  |
| ty_json | c_jsonpath | jsonpath | filter | $."a"[*]?(@ > 1) | exact |  |
| ty_json | c_jsonpath | jsonpath | root | $ | exact |  |
| ty_json | c_jsonpath | jsonpath | null | NULL | exact |  |
| ty_uuid_xml | c_uuid | uuid | zero | 00000000-0000-0000-0000-000000000000 | exact |  |
| ty_uuid_xml | c_uuid | uuid | v4 | a0eebc99-9c0b-4ef8-bb6d-6bb9bd380a11 | exact |  |
| ty_uuid_xml | c_uuid | uuid | upper | a0eebc99-9c0b-4ef8-bb6d-6bb9bd380a11 | exact |  |
| ty_uuid_xml | c_uuid | uuid | braced_bare | a0eebc99-9c0b-4ef8-bb6d-6bb9bd380a11 | exact |  |
| ty_uuid_xml | c_uuid | uuid | null | NULL | exact |  |
| ty_uuid_xml | c_xml | xml | element | <a b="1">x &amp; y</a> | exact |  |
| ty_uuid_xml | c_xml | xml | document | <r><c/></r> | exact |  |
| ty_uuid_xml | c_xml | xml | comment | <!-- c --> | exact |  |
| ty_uuid_xml | c_xml | xml | null | NULL | exact |  |
| ty_geometric | c_point | point | integers | (1,2) | exact |  |
| ty_geometric | c_point | point | floats | (1.5,-25000000000) | exact |  |
| ty_geometric | c_point | point | tenth | (0.1,0.2) | exact |  |
| ty_geometric | c_point | point | null | NULL | exact |  |
| ty_geometric | c_line | line | abc | {1,2,3} | exact |  |
| ty_geometric | c_line | line | horizontal | {0,-1,5} | exact |  |
| ty_geometric | c_line | line | null | NULL | exact |  |
| ty_geometric | c_lseg | lseg | diagonal | [(0,0),(1,1)] | exact |  |
| ty_geometric | c_lseg | lseg | null | NULL | exact |  |
| ty_geometric | c_box | box | unit | (1,1),(0,0) | exact |  |
| ty_geometric | c_box | box | null | NULL | exact |  |
| ty_geometric | c_path | path | closed | ((0,0),(1,1),(2,0)) | exact |  |
| ty_geometric | c_path | path | open | [(0,0),(1,1)] | exact |  |
| ty_geometric | c_path | path | null | NULL | exact |  |
| ty_geometric | c_polygon | polygon | triangle | ((0,0),(1,1),(1,0)) | exact |  |
| ty_geometric | c_polygon | polygon | null | NULL | exact |  |
| ty_geometric | c_circle | circle | five | <(1,1),5> | exact |  |
| ty_geometric | c_circle | circle | null | NULL | exact |  |
| ty_textsearch | c_tsvector | tsvector | positions | 'a':1 'b':2,3 'c' | exact |  |
| ty_textsearch | c_tsvector | tsvector | lexemes | 'cat':3 'fat':2 'mat':7 'quoted word':1 'sat':4 | exact |  |
| ty_textsearch | c_tsvector | tsvector | english | 'brown':3 'fox':4 'jump':5 'quick':2 | exact |  |
| ty_textsearch | c_tsvector | tsvector | empty |  | exact |  |
| ty_textsearch | c_tsvector | tsvector | rat | 'fat':1 'rat':2 | exact |  |
| ty_textsearch | c_tsvector | tsvector | null | NULL | exact |  |
| ty_textsearch | c_tsquery | tsquery | and | 'fat' & 'rat' | exact |  |
| ty_textsearch | c_tsquery | tsquery | phrase | 'a' <-> 'b' | exact |  |
| ty_textsearch | c_tsquery | tsquery | not_or | !'x' \| 'y' & 'z' | exact |  |
| ty_textsearch | c_tsquery | tsquery | prefix | 'a':* | exact |  |
| ty_textsearch | c_tsquery | tsquery | null | NULL | exact |  |
| ty_textsearch | c_gtsvector | gtsvector | null | NULL | exact |  |
| ty_range | c_int4range | int4range | half_open | [1,10) | exact |  |
| ty_range | c_int4range | int4range | overlapping | [5,15) | exact |  |
| ty_range | c_int4range | int4range | far | [20,30) | exact |  |
| ty_range | c_int4range | int4range | empty | empty | exact |  |
| ty_range | c_int4range | int4range | unbounded | (,) | exact |  |
| ty_range | c_int4range | int4range | open_end | [1,) | exact |  |
| ty_range | c_int4range | int4range | point | [3,4) | exact |  |
| ty_range | c_int4range | int4range | adjacent | [10,12) | exact |  |
| ty_range | c_int4range | int4range | null | NULL | exact |  |
| ty_range | c_int8range | int8range | above_2_53 | [9007199254740993,9223372036854775807) | exact |  |
| ty_range | c_int8range | int8range | null | NULL | exact |  |
| ty_range | c_numrange | numrange | closed | [0.5,1.5] | exact |  |
| ty_range | c_numrange | numrange | open_start | (0,) | exact |  |
| ty_range | c_numrange | numrange | precise | [1.000000000000000000001,2) | exact |  |
| ty_range | c_numrange | numrange | null | NULL | exact |  |
| ty_range | c_tsrange | tsrange | to_infinity | ["2020-01-01 00:00:00.123456",infinity) | exact |  |
| ty_range | c_tsrange | tsrange | open_start | (,"2020-01-01 00:00:00") | exact |  |
| ty_range | c_tsrange | tsrange | null | NULL | exact |  |
| ty_range | c_tstzrange | tstzrange | offsets | ["2019-12-31 19:00:00-05","2020-05-31 14:30:00-04") | exact |  |
| ty_range | c_tstzrange | tstzrange | null | NULL | exact |  |
| ty_range | c_daterange | daterange | to_infinity | [2024-01-01,infinity) | exact |  |
| ty_range | c_daterange | daterange | open_start | (,2024-01-01) | exact |  |
| ty_range | c_daterange | daterange | one_day | [2024-01-01,2024-01-02) | exact |  |
| ty_range | c_daterange | daterange | null | NULL | exact |  |
| ty_multirange | c_int4multirange | int4multirange | two | {[1,3),[5,7)} | exact |  |
| ty_multirange | c_int4multirange | int4multirange | empty | {} | exact |  |
| ty_multirange | c_int4multirange | int4multirange | unbounded | {(,)} | exact |  |
| ty_multirange | c_int4multirange | int4multirange | null | NULL | exact |  |
| ty_multirange | c_int8multirange | int8multirange | above_2_53 | {[9007199254740993,9007199254740995)} | exact |  |
| ty_multirange | c_int8multirange | int8multirange | null | NULL | exact |  |
| ty_multirange | c_nummultirange | nummultirange | two | {[0.5,1.5],[2,3]} | exact |  |
| ty_multirange | c_nummultirange | nummultirange | null | NULL | exact |  |
| ty_multirange | c_tsmultirange | tsmultirange | microseconds | {["2020-01-01 00:00:00.123456","2020-01-02 00:00:00")} | exact |  |
| ty_multirange | c_tsmultirange | tsmultirange | null | NULL | exact |  |
| ty_multirange | c_tstzmultirange | tstzmultirange | offsets | {["2019-12-31 19:00:00-05","2020-01-01 13:30:00-05")} | exact |  |
| ty_multirange | c_tstzmultirange | tstzmultirange | null | NULL | exact |  |
| ty_multirange | c_datemultirange | datemultirange | two | {[2024-01-01,2024-01-05),[2024-02-01,2024-02-03)} | exact |  |
| ty_multirange | c_datemultirange | datemultirange | null | NULL | exact |  |
| ty_system | c_aclitem | aclitem | grant | provisa=arwdDxt/provisa | exact |  |
| ty_system | c_aclitem | aclitem | null | NULL | exact |  |
| ty_system | c_int2vector | int2vector | three | 1 2 3 | exact |  |
| ty_system | c_int2vector | int2vector | empty |  | exact |  |
| ty_system | c_int2vector | int2vector | null | NULL | exact |  |
| ty_system | c_oidvector | oidvector | three | 1 2 3 | exact |  |
| ty_system | c_oidvector | oidvector | empty |  | exact |  |
| ty_system | c_oidvector | oidvector | null | NULL | exact |  |
| ty_system | c_tid | tid | first | (0,1) | exact |  |
| ty_system | c_tid | tid | max | (4294967295,65535) | exact |  |
| ty_system | c_tid | tid | null | NULL | exact |  |
| ty_system | c_pg_lsn | pg_lsn | mixed | 16/B374D848 | exact |  |
| ty_system | c_pg_lsn | pg_lsn | zero | 0/0 | exact |  |
| ty_system | c_pg_lsn | pg_lsn | max | FFFFFFFF/FFFFFFFF | exact |  |
| ty_system | c_pg_lsn | pg_lsn | null | NULL | exact |  |
| ty_system | c_pg_snapshot | pg_snapshot | running | 10:20:10,14,15 | exact |  |
| ty_system | c_pg_snapshot | pg_snapshot | none | 1:1: | exact |  |
| ty_system | c_pg_snapshot | pg_snapshot | null | NULL | exact |  |
| ty_system | c_txid_snapshot | txid_snapshot | running | 10:20:10,14,15 | exact |  |
| ty_system | c_txid_snapshot | txid_snapshot | null | NULL | exact |  |
| ty_system | c_refcursor | refcursor | named | cursor_1 | exact |  |
| ty_system | c_refcursor | refcursor | empty |  | exact |  |
| ty_system | c_refcursor | refcursor | null | NULL | exact |  |
| ty_system | c_regclass | regclass | catalog | pg_class | exact |  |
| ty_system | c_regclass | regclass | null | NULL | exact |  |
| ty_system | c_regcollation | regcollation | default | "default" | exact |  |
| ty_system | c_regcollation | regcollation | null | NULL | exact |  |
| ty_system | c_regconfig | regconfig | english | english | exact |  |
| ty_system | c_regconfig | regconfig | null | NULL | exact |  |
| ty_system | c_regdictionary | regdictionary | simple | simple | exact |  |
| ty_system | c_regdictionary | regdictionary | null | NULL | exact |  |
| ty_system | c_regnamespace | regnamespace | catalog | pg_catalog | exact |  |
| ty_system | c_regnamespace | regnamespace | null | NULL | exact |  |
| ty_system | c_regoper | regoper | cube_root | \|\|/ | exact |  |
| ty_system | c_regoper | regoper | null | NULL | exact |  |
| ty_system | c_regoperator | regoperator | plus | +(integer,integer) | exact |  |
| ty_system | c_regoperator | regoperator | null | NULL | exact |  |
| ty_system | c_regproc | regproc | now | now | exact |  |
| ty_system | c_regproc | regproc | null | NULL | exact |  |
| ty_system | c_regprocedure | regprocedure | now | now() | exact |  |
| ty_system | c_regprocedure | regprocedure | null | NULL | exact |  |
| ty_system | c_regrole | regrole | current | provisa | exact |  |
| ty_system | c_regrole | regrole | null | NULL | exact |  |
| ty_system | c_regtype | regtype | integer | integer | exact |  |
| ty_system | c_regtype | regtype | null | NULL | exact |  |
| ty_system | c_pg_node_tree | pg_node_tree | null | NULL | exact |  |
| ty_system | c_pg_ndistinct | pg_ndistinct | null | NULL | exact |  |
| ty_system | c_pg_dependencies | pg_dependencies | null | NULL | exact |  |
| ty_system | c_pg_mcv_list | pg_mcv_list | null | NULL | exact |  |
| ty_system | c_pg_brin_bloom_summary | pg_brin_bloom_summary | null | NULL | exact |  |
| ty_system | c_pg_brin_minmax_multi_summary | pg_brin_minmax_multi_summary | null | NULL | exact |  |
| ty_enum | c_enum | bench_mood | plain | sad | exact |  |
| ty_enum | c_enum | bench_mood | comma | a,b | exact |  |
| ty_enum | c_enum | bench_mood | quote | quo"te | exact |  |
| ty_enum | c_enum | bench_mood | space | with space | exact |  |
| ty_enum | c_enum | bench_mood | braces | {br} | exact |  |
| ty_enum | c_enum | bench_mood | null | NULL | exact |  |
| ty_composite | c_pair | bench_pair | plain | (1,x) | exact |  |
| ty_composite | c_pair | bench_pair | null_field_and_punctuation | (,"a,b ""q"" (p)") | exact |  |
| ty_composite | c_pair | bench_pair | all_null_fields | (,) | exact |  |
| ty_composite | c_pair | bench_pair | null | NULL | exact |  |
| ty_composite | c_nest | bench_nest | nested | ("(1,x)","{a,""b,c""}","2020-01-01 22:04:05.123456-05") | exact |  |
| ty_composite | c_nest | bench_nest | null | NULL | exact |  |
| ty_domain | c_posint | bench_posint | max | 2147483647 | exact |  |
| ty_domain | c_posint | bench_posint | one | 1 | exact |  |
| ty_domain | c_posint | bench_posint | null | NULL | exact |  |
| ty_domain | c_code | bench_code | letters | ABC | exact |  |
| ty_domain | c_code | bench_code | null | NULL | exact |  |
| ty_domain | c_price | bench_price | cents | 12.30 | exact |  |
| ty_domain | c_price | bench_price | big | 9999999999.99 | exact |  |
| ty_domain | c_price | bench_price | null | NULL | exact |  |
| ty_domain | c_instant | bench_instant | microseconds | 2020-01-01 22:04:05.123456-05 | changed | "2020-01-02T03:04:05.123456+00:00" |
| ty_domain | c_instant | bench_instant | infinity | infinity | exact |  |
| ty_domain | c_instant | bench_instant | null | NULL | exact |  |
| ty_domain | c_doc | bench_doc | object | {"a": null, "b": 1} | exact |  |
| ty_domain | c_doc | bench_doc | null | NULL | exact |  |
| ty_array | c_int4_arr | _int4 | empty | {} | exact |  |
| ty_array | c_int4_arr | _int4 | three | {1,2,3} | exact |  |
| ty_array | c_int4_arr | _int4 | null_element | {1,NULL,3} | exact |  |
| ty_array | c_int4_arr | _int4 | only_null | {NULL} | exact |  |
| ty_array | c_int4_arr | _int4 | two_d | {{1,2},{3,4}} | exact |  |
| ty_array | c_int4_arr | _int4 | two_by_three | {{1,2,3},{4,5,6}} | exact |  |
| ty_array | c_int4_arr | _int4 | lower_bound_2 | [2:3]={5,6} | changed | [5, 6] (lower bound not carried, by design) |
| ty_array | c_int4_arr | _int4 | lower_bound_0_2d | [0:1][0:1]={{1,2},{3,4}} | changed | [[1, 2], [3, 4]] (lower bound not carried, by design) |
| ty_array | c_int4_arr | _int4 | overlap_probe | {3,4,5} | exact |  |
| ty_array | c_int4_arr | _int4 | null | NULL | exact |  |
| ty_array | c_int8_arr | _int8 | above_2_53 | {9007199254740993,-9223372036854775808} | exact |  |
| ty_array | c_int8_arr | _int8 | null | NULL | exact |  |
| ty_array | c_text_arr | _text | empty | {} | exact |  |
| ty_array | c_text_arr | _text | plain | {a,b} | exact |  |
| ty_array | c_text_arr | _text | punctuation | {"a,b","with \\"quotes\\"","{braces}","back\\\\slash"," lead ","","NULL",NULL} | exact |  |
| ty_array | c_text_arr | _text | two_d | {{a,b},{c,d}} | exact |  |
| ty_array | c_text_arr | _text | lower_bound_3 | [3:4]={x,y} | changed | ["x", "y"] (lower bound not carried, by design) |
| ty_array | c_text_arr | _text | null | NULL | exact |  |
| ty_array | c_timestamptz_arr | _timestamptz | empty | {} | exact |  |
| ty_array | c_timestamptz_arr | _timestamptz | edges | {"2020-01-01 22:04:05.123456-05",infinity,-infinity,NULL} | changed | ["2020-01-02T03:04:05.123456", null, null, null] |
| ty_array | c_timestamptz_arr | _timestamptz | dst | {"2024-03-10 01:59:59.999999-05","2024-11-03 01:00:00-05"} | changed | ["2024-03-10T06:59:59.999999", "2024-11-03T06:00:00.000000"] |
| ty_array | c_timestamptz_arr | _timestamptz | null | NULL | exact |  |
| ty_array | c_timestamp_arr | _timestamp | edges | {"2020-01-02 03:04:05.123456",infinity,NULL} | changed | ["2020-01-02T03:04:05.123456", null, null] |
| ty_array | c_timestamp_arr | _timestamp | null | NULL | exact |  |
| ty_array | c_date_arr | _date | edges | {2024-02-29,infinity,"0044-03-15 BC",NULL} | exact |  |
| ty_array | c_date_arr | _date | null | NULL | exact |  |
| ty_array | c_jsonb_arr | _jsonb | empty | {} | refused | HTTP 422: {"detail":"c_jsonb_arr: postgres has no verified way to read a jsonb[] column as JSON (no… |
| ty_array | c_jsonb_arr | _jsonb | mixed | {"{\\"a\\": 1}","null",NULL,"[1, 2]"} | refused | HTTP 422: {"detail":"c_jsonb_arr: postgres has no verified way to read a jsonb[] column as JSON (no… |
| ty_array | c_jsonb_arr | _jsonb | null | NULL | refused | HTTP 422: {"detail":"c_jsonb_arr: postgres has no verified way to read a jsonb[] column as JSON (no… |
| ty_array | c_json_arr | _json | mixed | {"{\\"b\\":1,\\"a\\":2}","null",NULL} | refused | HTTP 422: {"detail":"c_json_arr: postgres has no verified way to read a json[] column as JSON (no v… |
| ty_array | c_json_arr | _json | null | NULL | refused | HTTP 422: {"detail":"c_json_arr: postgres has no verified way to read a json[] column as JSON (no v… |
| ty_array | c_numeric_arr | _numeric | edges | {1.10,NaN,Infinity,123456789012345678901234567890.123456789012345678901234567890,NULL} | exact |  |
| ty_array | c_numeric_arr | _numeric | null | NULL | exact |  |
| ty_array | c_float8_arr | _float8 | edges | {NaN,Infinity,-Infinity,0.1,NULL} | exact |  |
| ty_array | c_float8_arr | _float8 | null | NULL | exact |  |
| ty_array | c_enum_arr | _bench_mood | empty | {} | exact |  |
| ty_array | c_enum_arr | _bench_mood | labels | {sad,"a,b","quo\\"te","{br}",NULL} | exact |  |
| ty_array | c_enum_arr | _bench_mood | null | NULL | exact |  |
| ty_array | c_bool_arr | _bool | mixed | {t,f,NULL} | exact |  |
| ty_array | c_bool_arr | _bool | null | NULL | exact |  |
| ty_array | c_bytea_arr | _bytea | mixed | {"\\\\xdead","\\\\x",NULL} | exact |  |
| ty_array | c_bytea_arr | _bytea | null | NULL | exact |  |
| ty_array | c_uuid_arr | _uuid | two | {a0eebc99-9c0b-4ef8-bb6d-6bb9bd380a11,NULL} | exact |  |
| ty_array | c_uuid_arr | _uuid | null | NULL | exact |  |
| ty_array | c_interval_arr | _interval | mixed | {"1 year 2 mons 3 days 04:05:06.123456","-1 days",NULL} | exact |  |
| ty_array | c_interval_arr | _interval | null | NULL | exact |  |
| ty_array | c_inet_arr | _inet | mixed | {192.168.1.5/24,::1,NULL} | exact |  |
| ty_array | c_inet_arr | _inet | null | NULL | exact |  |
| ty_array | c_pair_arr | _bench_pair | mixed | {"(1,x)","(,\\"a,b\\")",NULL} | changed | [{"a": 1, "b": "x"}, {"a": null, "b": "a,b"}, null] |
| ty_array | c_pair_arr | _bench_pair | null | NULL | exact |  |
| ty_array | c_range_arr | _int4range | mixed | {"[1,3)",empty,NULL} | exact |  |
| ty_array | c_range_arr | _int4range | null | NULL | exact |  |
| ty_array_each | a_bool | _bool | first_and_null | {t,NULL} | exact |  |
| ty_array_each | a_bool | _bool | empty | {} | exact |  |
| ty_array_each | a_bool | _bool | null | NULL | exact |  |
| ty_array_each | a_int2 | _int2 | first_and_null | {32767,NULL} | exact |  |
| ty_array_each | a_int2 | _int2 | empty | {} | exact |  |
| ty_array_each | a_int2 | _int2 | null | NULL | exact |  |
| ty_array_each | a_int4 | _int4 | first_and_null | {2147483647,NULL} | exact |  |
| ty_array_each | a_int4 | _int4 | empty | {} | exact |  |
| ty_array_each | a_int4 | _int4 | null | NULL | exact |  |
| ty_array_each | a_int8 | _int8 | first_and_null | {9007199254740993,NULL} | exact |  |
| ty_array_each | a_int8 | _int8 | empty | {} | exact |  |
| ty_array_each | a_int8 | _int8 | null | NULL | exact |  |
| ty_array_each | a_oid | _oid | first_and_null | {4294967295,NULL} | exact |  |
| ty_array_each | a_oid | _oid | empty | {} | exact |  |
| ty_array_each | a_oid | _oid | null | NULL | exact |  |
| ty_array_each | a_xid | _xid | first_and_null | {4294967295,NULL} | exact |  |
| ty_array_each | a_xid | _xid | empty | {} | exact |  |
| ty_array_each | a_xid | _xid | null | NULL | exact |  |
| ty_array_each | a_xid8 | _xid8 | first_and_null | {18446744073709551615,NULL} | exact |  |
| ty_array_each | a_xid8 | _xid8 | empty | {} | exact |  |
| ty_array_each | a_xid8 | _xid8 | null | NULL | exact |  |
| ty_array_each | a_cid | _cid | first_and_null | {4294967295,NULL} | exact |  |
| ty_array_each | a_cid | _cid | empty | {} | exact |  |
| ty_array_each | a_cid | _cid | null | NULL | exact |  |
| ty_array_each | a_float4 | _float4 | first_and_null | {NaN,NULL} | exact |  |
| ty_array_each | a_float4 | _float4 | empty | {} | exact |  |
| ty_array_each | a_float4 | _float4 | null | NULL | exact |  |
| ty_array_each | a_float8 | _float8 | first_and_null | {NaN,NULL} | exact |  |
| ty_array_each | a_float8 | _float8 | empty | {} | exact |  |
| ty_array_each | a_float8 | _float8 | null | NULL | exact |  |
| ty_array_each | a_numeric | _numeric | first_and_null | {NaN,NULL} | exact |  |
| ty_array_each | a_numeric | _numeric | empty | {} | exact |  |
| ty_array_each | a_numeric | _numeric | null | NULL | exact |  |
| ty_array_each | a_numeric_20_5 | _numeric | first_and_null | {12345678901234.56789,NULL} | exact |  |
| ty_array_each | a_numeric_20_5 | _numeric | empty | {} | exact |  |
| ty_array_each | a_numeric_20_5 | _numeric | null | NULL | exact |  |
| ty_array_each | a_money | _money | first_and_null | {"$1,234.56",NULL} | changed | [1234.56, null] |
| ty_array_each | a_money | _money | empty | {} | exact |  |
| ty_array_each | a_money | _money | null | NULL | exact |  |
| ty_array_each | a_text | _text | first_and_null | {"",NULL} | exact |  |
| ty_array_each | a_text | _text | empty | {} | exact |  |
| ty_array_each | a_text | _text | null | NULL | exact |  |
| ty_array_each | a_varchar | _varchar | first_and_null | {abc,NULL} | exact |  |
| ty_array_each | a_varchar | _varchar | empty | {} | exact |  |
| ty_array_each | a_varchar | _varchar | null | NULL | exact |  |
| ty_array_each | a_varchar_10 | _varchar | first_and_null | {exactly10!,NULL} | exact |  |
| ty_array_each | a_varchar_10 | _varchar | empty | {} | exact |  |
| ty_array_each | a_varchar_10 | _varchar | null | NULL | exact |  |
| ty_array_each | a_bpchar | _bpchar | first_and_null | {"ab   ",NULL} | exact |  |
| ty_array_each | a_bpchar | _bpchar | empty | {} | exact |  |
| ty_array_each | a_bpchar | _bpchar | null | NULL | exact |  |
| ty_array_each | a_char | _char | first_and_null | {a,NULL} | exact |  |
| ty_array_each | a_char | _char | empty | {} | exact |  |
| ty_array_each | a_char | _char | null | NULL | exact |  |
| ty_array_each | a_name | _name | first_and_null | {pg_class,NULL} | exact |  |
| ty_array_each | a_name | _name | empty | {} | exact |  |
| ty_array_each | a_name | _name | null | NULL | exact |  |
| ty_array_each | a_bytea | _bytea | first_and_null | {"\\\\xdeadbeef",NULL} | exact |  |
| ty_array_each | a_bytea | _bytea | empty | {} | exact |  |
| ty_array_each | a_bytea | _bytea | null | NULL | exact |  |
| ty_array_each | a_bit | _bit | first_and_null | {10101010,NULL} | exact |  |
| ty_array_each | a_bit | _bit | empty | {} | exact |  |
| ty_array_each | a_bit | _bit | null | NULL | exact |  |
| ty_array_each | a_varbit | _varbit | first_and_null | {101,NULL} | exact |  |
| ty_array_each | a_varbit | _varbit | empty | {} | exact |  |
| ty_array_each | a_varbit | _varbit | null | NULL | exact |  |
| ty_array_each | a_date | _date | first_and_null | {2024-02-29,NULL} | exact |  |
| ty_array_each | a_date | _date | empty | {} | exact |  |
| ty_array_each | a_date | _date | null | NULL | exact |  |
| ty_array_each | a_time | _time | first_and_null | {00:00:00,NULL} | exact |  |
| ty_array_each | a_time | _time | empty | {} | exact |  |
| ty_array_each | a_time | _time | null | NULL | exact |  |
| ty_array_each | a_timetz | _timetz | first_and_null | {12:34:56.123456+05:30,NULL} | exact |  |
| ty_array_each | a_timetz | _timetz | empty | {} | exact |  |
| ty_array_each | a_timetz | _timetz | null | NULL | exact |  |
| ty_array_each | a_timestamp | _timestamp | first_and_null | {"2020-01-02 03:04:05.123456",NULL} | changed | ["2020-01-02T03:04:05.123456", null] |
| ty_array_each | a_timestamp | _timestamp | empty | {} | exact |  |
| ty_array_each | a_timestamp | _timestamp | null | NULL | exact |  |
| ty_array_each | a_timestamptz | _timestamptz | first_and_null | {"2020-01-01 22:04:05.123456-05",NULL} | changed | ["2020-01-02T03:04:05.123456", null] |
| ty_array_each | a_timestamptz | _timestamptz | empty | {} | exact |  |
| ty_array_each | a_timestamptz | _timestamptz | null | NULL | exact |  |
| ty_array_each | a_interval | _interval | first_and_null | {"1 year 2 mons 3 days 04:05:06.123456",NULL} | exact |  |
| ty_array_each | a_interval | _interval | empty | {} | exact |  |
| ty_array_each | a_interval | _interval | null | NULL | exact |  |
| ty_array_each | a_inet | _inet | first_and_null | {192.168.1.5/24,NULL} | exact |  |
| ty_array_each | a_inet | _inet | empty | {} | exact |  |
| ty_array_each | a_inet | _inet | null | NULL | exact |  |
| ty_array_each | a_cidr | _cidr | first_and_null | {10.0.0.0/8,NULL} | exact |  |
| ty_array_each | a_cidr | _cidr | empty | {} | exact |  |
| ty_array_each | a_cidr | _cidr | null | NULL | exact |  |
| ty_array_each | a_macaddr | _macaddr | first_and_null | {08:00:2b:01:02:03,NULL} | exact |  |
| ty_array_each | a_macaddr | _macaddr | empty | {} | exact |  |
| ty_array_each | a_macaddr | _macaddr | null | NULL | exact |  |
| ty_array_each | a_macaddr8 | _macaddr8 | first_and_null | {08:00:2b:01:02:03:04:05,NULL} | exact |  |
| ty_array_each | a_macaddr8 | _macaddr8 | empty | {} | exact |  |
| ty_array_each | a_macaddr8 | _macaddr8 | null | NULL | exact |  |
| ty_array_each | a_json | _json | first_and_null | {"{\\"b\\":1,\\"a\\":2}",NULL} | refused | HTTP 422: {"detail":"a_json: postgres has no verified way to read a json[] column as JSON (no verif… |
| ty_array_each | a_json | _json | empty | {} | refused | HTTP 422: {"detail":"a_json: postgres has no verified way to read a json[] column as JSON (no verif… |
| ty_array_each | a_json | _json | null | NULL | refused | HTTP 422: {"detail":"a_json: postgres has no verified way to read a json[] column as JSON (no verif… |
| ty_array_each | a_jsonb | _jsonb | first_and_null | {"{\\"a\\": 2, \\"bb\\": 1, \\"ccc\\": 3}",NULL} | refused | HTTP 422: {"detail":"a_jsonb: postgres has no verified way to read a jsonb[] column as JSON (no ver… |
| ty_array_each | a_jsonb | _jsonb | empty | {} | refused | HTTP 422: {"detail":"a_jsonb: postgres has no verified way to read a jsonb[] column as JSON (no ver… |
| ty_array_each | a_jsonb | _jsonb | null | NULL | refused | HTTP 422: {"detail":"a_jsonb: postgres has no verified way to read a jsonb[] column as JSON (no ver… |
| ty_array_each | a_jsonpath | _jsonpath | first_and_null | {"$.\\"a\\"[*]?(@ > 1)",NULL} | exact |  |
| ty_array_each | a_jsonpath | _jsonpath | empty | {} | exact |  |
| ty_array_each | a_jsonpath | _jsonpath | null | NULL | exact |  |
| ty_array_each | a_uuid | _uuid | first_and_null | {00000000-0000-0000-0000-000000000000,NULL} | exact |  |
| ty_array_each | a_uuid | _uuid | empty | {} | exact |  |
| ty_array_each | a_uuid | _uuid | null | NULL | exact |  |
| ty_array_each | a_xml | _xml | first_and_null | {"<a b=\\"1\\">x &amp; y</a>",NULL} | exact |  |
| ty_array_each | a_xml | _xml | empty | {} | exact |  |
| ty_array_each | a_xml | _xml | null | NULL | exact |  |
| ty_array_each | a_point | _point | first_and_null | {"(1,2)",NULL} | exact |  |
| ty_array_each | a_point | _point | empty | {} | exact |  |
| ty_array_each | a_point | _point | null | NULL | exact |  |
| ty_array_each | a_line | _line | first_and_null | {"{1,2,3}",NULL} | exact |  |
| ty_array_each | a_line | _line | empty | {} | exact |  |
| ty_array_each | a_line | _line | null | NULL | exact |  |
| ty_array_each | a_lseg | _lseg | first_and_null | {"[(0,0),(1,1)]",NULL} | exact |  |
| ty_array_each | a_lseg | _lseg | empty | {} | exact |  |
| ty_array_each | a_lseg | _lseg | null | NULL | exact |  |
| ty_array_each | a_box | _box | first_and_null | {(1,1),(0,0);NULL} | exact |  |
| ty_array_each | a_box | _box | empty | {} | exact |  |
| ty_array_each | a_box | _box | null | NULL | exact |  |
| ty_array_each | a_path | _path | first_and_null | {"((0,0),(1,1),(2,0))",NULL} | exact |  |
| ty_array_each | a_path | _path | empty | {} | exact |  |
| ty_array_each | a_path | _path | null | NULL | exact |  |
| ty_array_each | a_polygon | _polygon | first_and_null | {"((0,0),(1,1),(1,0))",NULL} | exact |  |
| ty_array_each | a_polygon | _polygon | empty | {} | exact |  |
| ty_array_each | a_polygon | _polygon | null | NULL | exact |  |
| ty_array_each | a_circle | _circle | first_and_null | {"<(1,1),5>",NULL} | exact |  |
| ty_array_each | a_circle | _circle | empty | {} | exact |  |
| ty_array_each | a_circle | _circle | null | NULL | exact |  |
| ty_array_each | a_tsvector | _tsvector | first_and_null | {"'a':1 'b':2,3 'c'",NULL} | exact |  |
| ty_array_each | a_tsvector | _tsvector | empty | {} | exact |  |
| ty_array_each | a_tsvector | _tsvector | null | NULL | exact |  |
| ty_array_each | a_tsquery | _tsquery | first_and_null | {"'fat' & 'rat'",NULL} | exact |  |
| ty_array_each | a_tsquery | _tsquery | empty | {} | exact |  |
| ty_array_each | a_tsquery | _tsquery | null | NULL | exact |  |
| ty_array_each | a_gtsvector | _gtsvector | first_and_null | {NULL,NULL} | exact |  |
| ty_array_each | a_gtsvector | _gtsvector | empty | {} | exact |  |
| ty_array_each | a_gtsvector | _gtsvector | null | NULL | exact |  |
| ty_array_each | a_int4range | _int4range | first_and_null | {"[1,10)",NULL} | exact |  |
| ty_array_each | a_int4range | _int4range | empty | {} | exact |  |
| ty_array_each | a_int4range | _int4range | null | NULL | exact |  |
| ty_array_each | a_int8range | _int8range | first_and_null | {"[9007199254740993,9223372036854775807)",NULL} | exact |  |
| ty_array_each | a_int8range | _int8range | empty | {} | exact |  |
| ty_array_each | a_int8range | _int8range | null | NULL | exact |  |
| ty_array_each | a_numrange | _numrange | first_and_null | {"[0.5,1.5]",NULL} | exact |  |
| ty_array_each | a_numrange | _numrange | empty | {} | exact |  |
| ty_array_each | a_numrange | _numrange | null | NULL | exact |  |
| ty_array_each | a_tsrange | _tsrange | first_and_null | {"[\\"2020-01-01 00:00:00.123456\\",infinity)",NULL} | exact |  |
| ty_array_each | a_tsrange | _tsrange | empty | {} | exact |  |
| ty_array_each | a_tsrange | _tsrange | null | NULL | exact |  |
| ty_array_each | a_tstzrange | _tstzrange | first_and_null | {"[\\"2019-12-31 19:00:00-05\\",\\"2020-05-31 14:30:00-04\\")",NULL} | exact |  |
| ty_array_each | a_tstzrange | _tstzrange | empty | {} | exact |  |
| ty_array_each | a_tstzrange | _tstzrange | null | NULL | exact |  |
| ty_array_each | a_daterange | _daterange | first_and_null | {"[2024-01-01,infinity)",NULL} | exact |  |
| ty_array_each | a_daterange | _daterange | empty | {} | exact |  |
| ty_array_each | a_daterange | _daterange | null | NULL | exact |  |
| ty_array_each | a_int4multirange | _int4multirange | first_and_null | {"{[1,3),[5,7)}",NULL} | exact |  |
| ty_array_each | a_int4multirange | _int4multirange | empty | {} | exact |  |
| ty_array_each | a_int4multirange | _int4multirange | null | NULL | exact |  |
| ty_array_each | a_int8multirange | _int8multirange | first_and_null | {"{[9007199254740993,9007199254740995)}",NULL} | exact |  |
| ty_array_each | a_int8multirange | _int8multirange | empty | {} | exact |  |
| ty_array_each | a_int8multirange | _int8multirange | null | NULL | exact |  |
| ty_array_each | a_nummultirange | _nummultirange | first_and_null | {"{[0.5,1.5],[2,3]}",NULL} | exact |  |
| ty_array_each | a_nummultirange | _nummultirange | empty | {} | exact |  |
| ty_array_each | a_nummultirange | _nummultirange | null | NULL | exact |  |
| ty_array_each | a_tsmultirange | _tsmultirange | first_and_null | {"{[\\"2020-01-01 00:00:00.123456\\",\\"2020-01-02 00:00:00\\")}",NULL} | exact |  |
| ty_array_each | a_tsmultirange | _tsmultirange | empty | {} | exact |  |
| ty_array_each | a_tsmultirange | _tsmultirange | null | NULL | exact |  |
| ty_array_each | a_tstzmultirange | _tstzmultirange | first_and_null | {"{[\\"2019-12-31 19:00:00-05\\",\\"2020-01-01 13:30:00-05\\")}",NULL} | exact |  |
| ty_array_each | a_tstzmultirange | _tstzmultirange | empty | {} | exact |  |
| ty_array_each | a_tstzmultirange | _tstzmultirange | null | NULL | exact |  |
| ty_array_each | a_datemultirange | _datemultirange | first_and_null | {"{[2024-01-01,2024-01-05),[2024-02-01,2024-02-03)}",NULL} | exact |  |
| ty_array_each | a_datemultirange | _datemultirange | empty | {} | exact |  |
| ty_array_each | a_datemultirange | _datemultirange | null | NULL | exact |  |
| ty_array_each | a_aclitem | _aclitem | first_and_null | {provisa=arwdDxt/provisa,NULL} | exact |  |
| ty_array_each | a_aclitem | _aclitem | empty | {} | exact |  |
| ty_array_each | a_aclitem | _aclitem | null | NULL | exact |  |
| ty_array_each | a_tid | _tid | first_and_null | {"(0,1)",NULL} | exact |  |
| ty_array_each | a_tid | _tid | empty | {} | exact |  |
| ty_array_each | a_tid | _tid | null | NULL | exact |  |
| ty_array_each | a_pg_lsn | _pg_lsn | first_and_null | {16/B374D848,NULL} | exact |  |
| ty_array_each | a_pg_lsn | _pg_lsn | empty | {} | exact |  |
| ty_array_each | a_pg_lsn | _pg_lsn | null | NULL | exact |  |
| ty_array_each | a_pg_snapshot | _pg_snapshot | first_and_null | {"10:20:10,14,15",NULL} | refused | HTTP 422: {"detail":"json.value_refused: the value of 'aPgSnapshot' is typed JSON but its text is n… |
| ty_array_each | a_pg_snapshot | _pg_snapshot | empty | {} | refused | HTTP 422: {"detail":"json.value_refused: the value of 'aPgSnapshot' is typed JSON but its text is n… |
| ty_array_each | a_pg_snapshot | _pg_snapshot | null | NULL | refused | HTTP 422: {"detail":"json.value_refused: the value of 'aPgSnapshot' is typed JSON but its text is n… |
| ty_array_each | a_txid_snapshot | _txid_snapshot | first_and_null | {"10:20:10,14,15",NULL} | exact |  |
| ty_array_each | a_txid_snapshot | _txid_snapshot | empty | {} | exact |  |
| ty_array_each | a_txid_snapshot | _txid_snapshot | null | NULL | exact |  |
| ty_array_each | a_refcursor | _refcursor | first_and_null | {cursor_1,NULL} | exact |  |
| ty_array_each | a_refcursor | _refcursor | empty | {} | exact |  |
| ty_array_each | a_refcursor | _refcursor | null | NULL | exact |  |
| ty_array_each | a_regclass | _regclass | first_and_null | {pg_class,NULL} | exact |  |
| ty_array_each | a_regclass | _regclass | empty | {} | exact |  |
| ty_array_each | a_regclass | _regclass | null | NULL | exact |  |
| ty_array_each | a_regcollation | _regcollation | first_and_null | {"\\"default\\"",NULL} | exact |  |
| ty_array_each | a_regcollation | _regcollation | empty | {} | exact |  |
| ty_array_each | a_regcollation | _regcollation | null | NULL | exact |  |
| ty_array_each | a_regconfig | _regconfig | first_and_null | {english,NULL} | exact |  |
| ty_array_each | a_regconfig | _regconfig | empty | {} | exact |  |
| ty_array_each | a_regconfig | _regconfig | null | NULL | exact |  |
| ty_array_each | a_regdictionary | _regdictionary | first_and_null | {simple,NULL} | exact |  |
| ty_array_each | a_regdictionary | _regdictionary | empty | {} | exact |  |
| ty_array_each | a_regdictionary | _regdictionary | null | NULL | exact |  |
| ty_array_each | a_regnamespace | _regnamespace | first_and_null | {pg_catalog,NULL} | exact |  |
| ty_array_each | a_regnamespace | _regnamespace | empty | {} | exact |  |
| ty_array_each | a_regnamespace | _regnamespace | null | NULL | exact |  |
| ty_array_each | a_regoper | _regoper | first_and_null | {\|\|/,NULL} | exact |  |
| ty_array_each | a_regoper | _regoper | empty | {} | exact |  |
| ty_array_each | a_regoper | _regoper | null | NULL | exact |  |
| ty_array_each | a_regoperator | _regoperator | first_and_null | {"+(integer,integer)",NULL} | exact |  |
| ty_array_each | a_regoperator | _regoperator | empty | {} | exact |  |
| ty_array_each | a_regoperator | _regoperator | null | NULL | exact |  |
| ty_array_each | a_regproc | _regproc | first_and_null | {now,NULL} | exact |  |
| ty_array_each | a_regproc | _regproc | empty | {} | exact |  |
| ty_array_each | a_regproc | _regproc | null | NULL | exact |  |
| ty_array_each | a_regprocedure | _regprocedure | first_and_null | {now(),NULL} | exact |  |
| ty_array_each | a_regprocedure | _regprocedure | empty | {} | exact |  |
| ty_array_each | a_regprocedure | _regprocedure | null | NULL | exact |  |
| ty_array_each | a_regrole | _regrole | first_and_null | {provisa,NULL} | exact |  |
| ty_array_each | a_regrole | _regrole | empty | {} | exact |  |
| ty_array_each | a_regrole | _regrole | null | NULL | exact |  |
| ty_array_each | a_regtype | _regtype | first_and_null | {integer,NULL} | exact |  |
| ty_array_each | a_regtype | _regtype | empty | {} | exact |  |
| ty_array_each | a_regtype | _regtype | null | NULL | exact |  |
| ty_array_each | a_enum | _bench_mood | first_and_null | {sad,NULL} | exact |  |
| ty_array_each | a_enum | _bench_mood | empty | {} | exact |  |
| ty_array_each | a_enum | _bench_mood | null | NULL | exact |  |
| ty_array_each | a_pair | _bench_pair | first_and_null | {"(1,x)",NULL} | changed | [{"a": 1, "b": "x"}, null] |
| ty_array_each | a_pair | _bench_pair | empty | {} | exact |  |
| ty_array_each | a_pair | _bench_pair | null | NULL | exact |  |
| ty_array_each | a_nest | _bench_nest | first_and_null | {"(\\"(1,x)\\",\\"{a,\\"\\"b,c\\"\\"}\\",\\"2020-01-01 22:04:05.123456-05\\")",NULL} | changed | [{"p": {"a": 1, "b": "x"}, "ts": "2020-01-01T22:04:05.123456-05:00", "tags": ["a", "b,c"]}, null] |
| ty_array_each | a_nest | _bench_nest | empty | {} | exact |  |
| ty_array_each | a_nest | _bench_nest | null | NULL | exact |  |
| ty_array_each | a_posint | _bench_posint | first_and_null | {2147483647,NULL} | exact |  |
| ty_array_each | a_posint | _bench_posint | empty | {} | exact |  |
| ty_array_each | a_posint | _bench_posint | null | NULL | exact |  |
| ty_array_each | a_code | _bench_code | first_and_null | {ABC,NULL} | exact |  |
| ty_array_each | a_code | _bench_code | empty | {} | exact |  |
| ty_array_each | a_code | _bench_code | null | NULL | exact |  |
| ty_array_each | a_price | _bench_price | first_and_null | {12.30,NULL} | exact |  |
| ty_array_each | a_price | _bench_price | empty | {} | exact |  |
| ty_array_each | a_price | _bench_price | null | NULL | exact |  |
| ty_array_each | a_instant | _bench_instant | first_and_null | {"2020-01-01 22:04:05.123456-05",NULL} | changed | ["2020-01-01T22:04:05.123456-05:00", null] |
| ty_array_each | a_instant | _bench_instant | empty | {} | exact |  |
| ty_array_each | a_instant | _bench_instant | null | NULL | exact |  |
| ty_array_each | a_doc | _bench_doc | first_and_null | {"{\\"a\\": null, \\"b\\": 1}",NULL} | exact |  |
| ty_array_each | a_doc | _bench_doc | empty | {} | exact |  |
| ty_array_each | a_doc | _bench_doc | null | NULL | exact |  |

#### Filters

##### Equality on each type: 97 exact, 0 wrong rows, 6 not expressible

| case | filter | grade | detail |
|---|---|---|---|
| eq:ty_integer.c_bool | c_bool = t | exact |  |
| eq:ty_integer.c_int2 | c_int2 = 32767 | exact |  |
| eq:ty_integer.c_int4 | c_int4 = 2147483647 | exact |  |
| eq:ty_integer.c_int8 | c_int8 = 9007199254740993 | exact |  |
| eq:ty_integer.c_oid | c_oid = 4294967295 | exact |  |
| eq:ty_integer.c_xid | c_xid = 4294967295 | exact |  |
| eq:ty_integer.c_xid8 | c_xid8 = 18446744073709551615 | exact |  |
| eq:ty_integer.c_cid | c_cid = 4294967295 | exact |  |
| eq:ty_number.c_float4 | c_float4 = NaN | not expressible | a Float holds no NaN |
| eq:ty_number.c_float8 | c_float8 = NaN | not expressible | a Float holds no NaN |
| eq:ty_number.c_numeric | c_numeric = NaN | not expressible | a Float holds no NaN |
| eq:ty_number.c_numeric_20_5 | c_numeric_20_5 = 12345678901234.56789 | exact |  |
| eq:ty_number.c_money | c_money = $1,234.56 | exact |  |
| eq:ty_text.c_text | c_text =  | exact |  |
| eq:ty_text.c_varchar | c_varchar = abc | exact |  |
| eq:ty_text.c_varchar_10 | c_varchar_10 = exactly10! | exact |  |
| eq:ty_text.c_bpchar | c_bpchar = ab    | exact |  |
| eq:ty_text.c_char | c_char = a | exact |  |
| eq:ty_text.c_name | c_name = pg_class | exact |  |
| eq:ty_binary.c_bytea | c_bytea = \\xdeadbeef | exact |  |
| eq:ty_binary.c_bit | c_bit = 10101010 | exact |  |
| eq:ty_binary.c_varbit | c_varbit = 101 | exact |  |
| eq:ty_datetime.c_date | c_date = 2024-02-29 | exact |  |
| eq:ty_datetime.c_time | c_time = 00:00:00 | exact |  |
| eq:ty_datetime.c_timetz | c_timetz = 12:34:56.123456+05:30 | exact |  |
| eq:ty_datetime.c_timestamp | c_timestamp = 2020-01-02 03:04:05.123456 | exact |  |
| eq:ty_datetime.c_timestamptz | c_timestamptz = 2020-01-01 22:04:05.123456-05 | exact |  |
| eq:ty_datetime.c_interval | c_interval = 1 year 2 mons 3 days 04:05:06.123456 | exact |  |
| eq:ty_network.c_inet | c_inet = 192.168.1.5/24 | exact |  |
| eq:ty_network.c_cidr | c_cidr = 10.0.0.0/8 | exact |  |
| eq:ty_network.c_macaddr | c_macaddr = 08:00:2b:01:02:03 | exact |  |
| eq:ty_network.c_macaddr8 | c_macaddr8 = 08:00:2b:01:02:03:04:05 | exact |  |
| eq:ty_json.c_json | c_json = {"b":1,"a":2} | not expressible | no operator eq; offers: is_null |
| eq:ty_json.c_jsonb | c_jsonb = {"a": 2, "bb": 1, "ccc": 3} | exact |  |
| eq:ty_json.c_jsonpath | c_jsonpath = $."a"[*]?(@ > 1) | exact |  |
| eq:ty_uuid_xml.c_uuid | c_uuid = 00000000-0000-0000-0000-000000000000 | exact |  |
| eq:ty_uuid_xml.c_xml | c_xml = <a b="1">x &amp; y</a> | exact |  |
| eq:ty_geometric.c_point | c_point = (1,2) | exact |  |
| eq:ty_geometric.c_line | c_line = {1,2,3} | exact |  |
| eq:ty_geometric.c_lseg | c_lseg = [(0,0),(1,1)] | exact |  |
| eq:ty_geometric.c_box | c_box = (1,1),(0,0) | exact |  |
| eq:ty_geometric.c_path | c_path = ((0,0),(1,1),(2,0)) | exact |  |
| eq:ty_geometric.c_polygon | c_polygon = ((0,0),(1,1),(1,0)) | exact |  |
| eq:ty_geometric.c_circle | c_circle = <(1,1),5> | exact |  |
| eq:ty_textsearch.c_tsvector | c_tsvector = 'a':1 'b':2,3 'c' | exact |  |
| eq:ty_textsearch.c_tsquery | c_tsquery = 'fat' & 'rat' | exact |  |
| eq:ty_range.c_int4range | c_int4range = [1,10) | exact |  |
| eq:ty_range.c_int8range | c_int8range = [9007199254740993,9223372036854775807) | exact |  |
| eq:ty_range.c_numrange | c_numrange = [0.5,1.5] | exact |  |
| eq:ty_range.c_tsrange | c_tsrange = ["2020-01-01 00:00:00.123456",infinity) | exact |  |
| eq:ty_range.c_tstzrange | c_tstzrange = ["2019-12-31 19:00:00-05","2020-05-31 1… | exact |  |
| eq:ty_range.c_daterange | c_daterange = [2024-01-01,infinity) | exact |  |
| eq:ty_multirange.c_int4multirange | c_int4multirange = {[1,3),[5,7)} | exact |  |
| eq:ty_multirange.c_int8multirange | c_int8multirange = {[9007199254740993,9007199254740995)} | exact |  |
| eq:ty_multirange.c_nummultirange | c_nummultirange = {[0.5,1.5],[2,3]} | exact |  |
| eq:ty_multirange.c_tsmultirange | c_tsmultirange = {["2020-01-01 00:00:00.123456","2020-01… | exact |  |
| eq:ty_multirange.c_tstzmultirange | c_tstzmultirange = {["2019-12-31 19:00:00-05","2020-01-01 … | exact |  |
| eq:ty_multirange.c_datemultirange | c_datemultirange = {[2024-01-01,2024-01-05),[2024-02-01,20… | exact |  |
| eq:ty_system.c_aclitem | c_aclitem = provisa=arwdDxt/provisa | exact |  |
| eq:ty_system.c_int2vector | c_int2vector = 1 2 3 | exact |  |
| eq:ty_system.c_oidvector | c_oidvector = 1 2 3 | exact |  |
| eq:ty_system.c_tid | c_tid = (0,1) | exact |  |
| eq:ty_system.c_pg_lsn | c_pg_lsn = 16/B374D848 | exact |  |
| eq:ty_system.c_pg_snapshot | c_pg_snapshot = 10:20:10,14,15 | exact |  |
| eq:ty_system.c_txid_snapshot | c_txid_snapshot = 10:20:10,14,15 | exact |  |
| eq:ty_system.c_refcursor | c_refcursor = cursor_1 | exact |  |
| eq:ty_system.c_regclass | c_regclass = pg_class | exact |  |
| eq:ty_system.c_regcollation | c_regcollation = "default" | exact |  |
| eq:ty_system.c_regconfig | c_regconfig = english | exact |  |
| eq:ty_system.c_regdictionary | c_regdictionary = simple | exact |  |
| eq:ty_system.c_regnamespace | c_regnamespace = pg_catalog | exact |  |
| eq:ty_system.c_regoper | c_regoper = \|\|/ | exact |  |
| eq:ty_system.c_regoperator | c_regoperator = +(integer,integer) | exact |  |
| eq:ty_system.c_regproc | c_regproc = now | exact |  |
| eq:ty_system.c_regprocedure | c_regprocedure = now() | exact |  |
| eq:ty_system.c_regrole | c_regrole = provisa | exact |  |
| eq:ty_system.c_regtype | c_regtype = integer | exact |  |
| eq:ty_enum.c_enum | c_enum = sad | exact |  |
| eq:ty_composite.c_pair | c_pair = (1,x) | exact |  |
| eq:ty_composite.c_nest | c_nest = ("(1,x)","{a,""b,c""}","2020-01-01 22:0… | exact |  |
| eq:ty_domain.c_posint | c_posint = 2147483647 | exact |  |
| eq:ty_domain.c_code | c_code = ABC | exact |  |
| eq:ty_domain.c_price | c_price = 12.30 | exact |  |
| eq:ty_domain.c_instant | c_instant = 2020-01-01 22:04:05.123456-05 | exact |  |
| eq:ty_domain.c_doc | c_doc = {"a": null, "b": 1} | exact |  |
| eq:ty_array.c_int4_arr | c_int4_arr = {} | exact |  |
| eq:ty_array.c_int8_arr | c_int8_arr = {9007199254740993,-9223372036854775808} | exact |  |
| eq:ty_array.c_text_arr | c_text_arr = {} | exact |  |
| eq:ty_array.c_timestamptz_arr | c_timestamptz_arr = {} | exact |  |
| eq:ty_array.c_timestamp_arr | c_timestamp_arr = {"2020-01-02 03:04:05.123456",infinity,… | exact |  |
| eq:ty_array.c_date_arr | c_date_arr = {2024-02-29,infinity,"0044-03-15 BC",NU… | exact |  |
| eq:ty_array.c_jsonb_arr | c_jsonb_arr = {} | not expressible | HTTP 422: {"detail":"c_jsonb_arr: postgres has no verified way to read a jsonb[] column as JSON (no… |
| eq:ty_array.c_json_arr | c_json_arr = {"{\\"b\\":1,\\"a\\":2}","null",NULL} | not expressible | HTTP 422: {"detail":"c_json_arr: postgres has no verified way to read a json[] column as JSON (no v… |
| eq:ty_array.c_numeric_arr | c_numeric_arr = {1.10,NaN,Infinity,12345678901234567890… | exact |  |
| eq:ty_array.c_float8_arr | c_float8_arr = {NaN,Infinity,-Infinity,0.1,NULL} | exact |  |
| eq:ty_array.c_enum_arr | c_enum_arr = {} | exact |  |
| eq:ty_array.c_bool_arr | c_bool_arr = {t,f,NULL} | exact |  |
| eq:ty_array.c_bytea_arr | c_bytea_arr = {"\\\\xdead","\\\\x",NULL} | exact |  |
| eq:ty_array.c_uuid_arr | c_uuid_arr = {a0eebc99-9c0b-4ef8-bb6d-6bb9bd380a11,N… | exact |  |
| eq:ty_array.c_interval_arr | c_interval_arr = {"1 year 2 mons 3 days 04:05:06.123456"… | exact |  |
| eq:ty_array.c_inet_arr | c_inet_arr = {192.168.1.5/24,::1,NULL} | exact |  |
| eq:ty_array.c_pair_arr | c_pair_arr = {"(1,x)","(,\\"a,b\\")",NULL} | exact |  |
| eq:ty_array.c_range_arr | c_range_arr = {"[1,3)",empty,NULL} | exact |  |

##### Each type's own operators: 7 exact, 0 wrong rows, 12 not expressible

| case | filter | grade | detail |
|---|---|---|---|
| jsonb_contains | c_jsonb @> '{"a":1}' | exact |  |
| jsonb_contained_by | c_jsonb <@ '{"a":1,"b":2,"c":3}' | exact |  |
| jsonb_has_key | c_jsonb ? 'a' | exact |  |
| jsonb_has_any_key | c_jsonb ?\| ARRAY['k','b'] | exact |  |
| jsonb_has_all_keys | c_jsonb ?& ARRAY['a','b'] | exact |  |
| jsonb_path_exists | c_jsonb @? '$.a.b[*] ? (@ == 2)' | not expressible | no such operator; the filter offers: eq, neq, is_null, contains, contained_in, has_key, has_keys_an… |
| array_contains | c_int4_arr @> ARRAY[1] | not expressible | no such operator; the filter offers: eq, neq, is_null, contains, contained_in |
| array_overlaps | c_int4_arr && ARRAY[3,9] | not expressible | no such operator; the filter offers: eq, neq, is_null, contains, contained_in |
| array_contained_by | c_int4_arr <@ ARRAY[1,2,3,4] | not expressible | no such operator; the filter offers: eq, neq, is_null, contains, contained_in |
| array_element_equals | 'b' = ANY(c_text_arr) | not expressible | no such operator; the filter offers: eq, neq, is_null, contains, contained_in |
| range_overlaps | c_int4range && '[8,12)' | not expressible | no such operator; the filter offers: eq, neq, in, nin, is_null, gt, gte, lt, lte, like, ilike, nlik… |
| range_contains_element | c_int4range @> 9 | not expressible | no such operator; the filter offers: eq, neq, in, nin, is_null, gt, gte, lt, lte, like, ilike, nlik… |
| range_adjacent | c_int4range -\|- '[10,12)' | not expressible | no such operator; the filter offers: eq, neq, in, nin, is_null, gt, gte, lt, lte, like, ilike, nlik… |
| fulltext_match | c_tsvector @@ 'fat & rat' | not expressible | no such operator; the filter offers: eq, neq, in, nin, is_null, gt, gte, lt, lte, like, ilike, nlik… |
| inet_contained_in_net | c_inet <<= '10.0.0.0/8' | not expressible | no such operator; the filter offers: eq, neq, in, nin, is_null, gt, gte, lt, lte, like, ilike, nlik… |
| cidr_contains_host | c_cidr >>= '192.168.100.200' | not expressible | no such operator; the filter offers: eq, neq, in, nin, is_null, gt, gte, lt, lte, like, ilike, nlik… |
| interval_greater_than | c_interval > '1 day' | exact |  |
| timestamptz_after | c_timestamptz > '2024-01-01 00:00:00+00' | exact |  |
| timestamptz_plus_interval_after | c_timestamptz + interval '1 day' > '2024-11-03 06:00:00+00' | not expressible | no such operator; the filter offers: eq, neq, in, nin, is_null, gt, gte, lt, lte |

### Hasura v2 Community Edition

PostgreSQL 16.16 (Debian 16.16-1.pgdg13+1), session time zone America/New_York. Graded against PostgreSQL's text of each value.

#### Values by family

| table | exact | changed | refused | total |
|---|---:|---:|---:|---:|
| ty_integer | 24 | 0 | 0 | 24 |
| ty_number | 36 | 0 | 0 | 36 |
| ty_text | 22 | 0 | 0 | 22 |
| ty_binary | 13 | 0 | 0 | 13 |
| ty_datetime | 36 | 18 | 0 | 54 |
| ty_network | 17 | 0 | 0 | 17 |
| ty_json | 19 | 7 | 0 | 26 |
| ty_uuid_xml | 9 | 0 | 0 | 9 |
| ty_geometric | 18 | 0 | 0 | 18 |
| ty_textsearch | 12 | 0 | 0 | 12 |
| ty_range | 24 | 0 | 0 | 24 |
| ty_multirange | 14 | 0 | 0 | 14 |
| ty_system | 47 | 4 | 0 | 51 |
| ty_enum | 6 | 0 | 0 | 6 |
| ty_composite | 2 | 4 | 0 | 6 |
| ty_domain | 12 | 1 | 0 | 13 |
| ty_array | 43 | 9 | 0 | 52 |
| ty_array_each | 246 | 6 | 0 | 252 |
| **all** | **600** | **49** | **0** | **649** |

#### Every value

| table | column | type | case | PostgreSQL text | grade | returned or error |
|---|---|---|---|---|---|---|
| ty_integer | c_bool | bool | true | t | exact |  |
| ty_integer | c_bool | bool | false | f | exact |  |
| ty_integer | c_bool | bool | null | NULL | exact |  |
| ty_integer | c_int2 | int2 | max | 32767 | exact |  |
| ty_integer | c_int2 | int2 | min | -32768 | exact |  |
| ty_integer | c_int2 | int2 | zero | 0 | exact |  |
| ty_integer | c_int2 | int2 | null | NULL | exact |  |
| ty_integer | c_int4 | int4 | max | 2147483647 | exact |  |
| ty_integer | c_int4 | int4 | min | -2147483648 | exact |  |
| ty_integer | c_int4 | int4 | null | NULL | exact |  |
| ty_integer | c_int8 | int8 | above_2_53 | 9007199254740993 | exact |  |
| ty_integer | c_int8 | int8 | 2_53 | 9007199254740992 | exact |  |
| ty_integer | c_int8 | int8 | max | 9223372036854775807 | exact |  |
| ty_integer | c_int8 | int8 | min | -9223372036854775808 | exact |  |
| ty_integer | c_int8 | int8 | null | NULL | exact |  |
| ty_integer | c_oid | oid | max | 4294967295 | exact |  |
| ty_integer | c_oid | oid | zero | 0 | exact |  |
| ty_integer | c_oid | oid | null | NULL | exact |  |
| ty_integer | c_xid | xid | max | 4294967295 | exact |  |
| ty_integer | c_xid | xid | null | NULL | exact |  |
| ty_integer | c_xid8 | xid8 | max | 18446744073709551615 | exact |  |
| ty_integer | c_xid8 | xid8 | null | NULL | exact |  |
| ty_integer | c_cid | cid | max | 4294967295 | exact |  |
| ty_integer | c_cid | cid | null | NULL | exact |  |
| ty_number | c_float4 | float4 | nan | NaN | exact |  |
| ty_number | c_float4 | float4 | infinity | Infinity | exact |  |
| ty_number | c_float4 | float4 | neg_infinity | -Infinity | exact |  |
| ty_number | c_float4 | float4 | tenth | 0.1 | exact |  |
| ty_number | c_float4 | float4 | above_2_24 | 1.6777216e+07 | exact |  |
| ty_number | c_float4 | float4 | max | 3.4028235e+38 | exact |  |
| ty_number | c_float4 | float4 | denormal | 1e-45 | exact |  |
| ty_number | c_float4 | float4 | neg_zero | -0 | exact |  |
| ty_number | c_float4 | float4 | null | NULL | exact |  |
| ty_number | c_float8 | float8 | nan | NaN | exact |  |
| ty_number | c_float8 | float8 | infinity | Infinity | exact |  |
| ty_number | c_float8 | float8 | neg_infinity | -Infinity | exact |  |
| ty_number | c_float8 | float8 | tenth | 0.1 | exact |  |
| ty_number | c_float8 | float8 | sum_noise | 0.30000000000000004 | exact |  |
| ty_number | c_float8 | float8 | max | 1.7976931348623157e+308 | exact |  |
| ty_number | c_float8 | float8 | denormal | 5e-324 | exact |  |
| ty_number | c_float8 | float8 | neg_zero | -0 | exact |  |
| ty_number | c_float8 | float8 | above_2_53 | 9.007199254740992e+15 | exact |  |
| ty_number | c_float8 | float8 | null | NULL | exact |  |
| ty_number | c_numeric | numeric | nan | NaN | exact |  |
| ty_number | c_numeric | numeric | infinity | Infinity | exact |  |
| ty_number | c_numeric | numeric | neg_infinity | -Infinity | exact |  |
| ty_number | c_numeric | numeric | full_precision | 123456789012345678901234567890.123456789012345678901234567890 | exact |  |
| ty_number | c_numeric | numeric | tiny | 0.000000000000000000000000000001 | exact |  |
| ty_number | c_numeric | numeric | trailing_zero | 0.10 | exact |  |
| ty_number | c_numeric | numeric | neg_zero | 0.0 | exact |  |
| ty_number | c_numeric | numeric | huge | 99999999999999999999999999999999999999.9999 | exact |  |
| ty_number | c_numeric | numeric | null | NULL | exact |  |
| ty_number | c_numeric_20_5 | numeric | scaled | 12345678901234.56789 | exact |  |
| ty_number | c_numeric_20_5 | numeric | neg_small | -0.00001 | exact |  |
| ty_number | c_numeric_20_5 | numeric | null | NULL | exact |  |
| ty_number | c_money | money | amount | $1,234.56 | exact |  |
| ty_number | c_money | money | negative | -$0.01 | exact |  |
| ty_number | c_money | money | max | $92,233,720,368,547,758.07 | exact |  |
| ty_number | c_money | money | zero | $0.00 | exact |  |
| ty_number | c_money | money | null | NULL | exact |  |
| ty_text | c_text | text | empty |  | exact |  |
| ty_text | c_text | text | padded |  lead and trail  | exact |  |
| ty_text | c_text | text | unicode | héllo ✓ 🙂 | exact |  |
| ty_text | c_text | text | control | line1⏎line2⇥tab | exact |  |
| ty_text | c_text | text | quote_backslash | "quoted" \\ back | exact |  |
| ty_text | c_text | text | null_word | NULL | exact |  |
| ty_text | c_text | text | long | abababababababababababababababababababababababababababababababababababababababababababababababababa… | exact |  |
| ty_text | c_text | text | null | NULL | exact |  |
| ty_text | c_varchar | varchar | plain | abc | exact |  |
| ty_text | c_varchar | varchar | empty |  | exact |  |
| ty_text | c_varchar | varchar | null | NULL | exact |  |
| ty_text | c_varchar_10 | varchar | full | exactly10! | exact |  |
| ty_text | c_varchar_10 | varchar | null | NULL | exact |  |
| ty_text | c_bpchar | bpchar | padded | ab    | exact |  |
| ty_text | c_bpchar | bpchar | full | abcde | exact |  |
| ty_text | c_bpchar | bpchar | null | NULL | exact |  |
| ty_text | c_char | char | letter | a | exact |  |
| ty_text | c_char | char | empty |  | exact |  |
| ty_text | c_char | char | null | NULL | exact |  |
| ty_text | c_name | name | catalog | pg_class | exact |  |
| ty_text | c_name | name | spaces | a name with spaces | exact |  |
| ty_text | c_name | name | null | NULL | exact |  |
| ty_binary | c_bytea | bytea | deadbeef | \\xdeadbeef | exact |  |
| ty_binary | c_bytea | bytea | empty | \\x | exact |  |
| ty_binary | c_bytea | bytea | nul_byte | \\x00 | exact |  |
| ty_binary | c_bytea | bytea | high_and_nul | \\x00ff00 | exact |  |
| ty_binary | c_bytea | bytea | long | \\xabababababababababababababababababababababababababababababababababababababababababababababababab… | exact |  |
| ty_binary | c_bytea | bytea | null | NULL | exact |  |
| ty_binary | c_bit | bit | pattern | 10101010 | exact |  |
| ty_binary | c_bit | bit | zero | 00000000 | exact |  |
| ty_binary | c_bit | bit | null | NULL | exact |  |
| ty_binary | c_varbit | varbit | short | 101 | exact |  |
| ty_binary | c_varbit | varbit | empty |  | exact |  |
| ty_binary | c_varbit | varbit | one | 1 | exact |  |
| ty_binary | c_varbit | varbit | null | NULL | exact |  |
| ty_datetime | c_date | date | leap_day | 2024-02-29 | exact |  |
| ty_datetime | c_date | date | infinity | infinity | exact |  |
| ty_datetime | c_date | date | neg_infinity | -infinity | exact |  |
| ty_datetime | c_date | date | year_1 | 0001-01-01 | exact |  |
| ty_datetime | c_date | date | bc | 0044-03-15 BC | exact |  |
| ty_datetime | c_date | date | min | 4713-01-01 BC | exact |  |
| ty_datetime | c_date | date | year_10000 | 10000-01-01 | exact |  |
| ty_datetime | c_date | date | max | 5874897-12-31 | exact |  |
| ty_datetime | c_date | date | null | NULL | exact |  |
| ty_datetime | c_time | time | midnight | 00:00:00 | exact |  |
| ty_datetime | c_time | time | microseconds | 12:34:56.123456 | exact |  |
| ty_datetime | c_time | time | last_microsecond | 23:59:59.999999 | exact |  |
| ty_datetime | c_time | time | end_of_day | 24:00:00 | exact |  |
| ty_datetime | c_time | time | null | NULL | exact |  |
| ty_datetime | c_timetz | timetz | offset_530 | 12:34:56.123456+05:30 | exact |  |
| ty_datetime | c_timetz | timetz | max_offset | 23:59:59.999999-15:59 | exact |  |
| ty_datetime | c_timetz | timetz | utc | 00:00:00+00 | exact |  |
| ty_datetime | c_timetz | timetz | null | NULL | exact |  |
| ty_datetime | c_timestamp | timestamp | microseconds | 2020-01-02 03:04:05.123456 | changed | "2020-01-02T03:04:05.123456" |
| ty_datetime | c_timestamp | timestamp | infinity | infinity | exact |  |
| ty_datetime | c_timestamp | timestamp | neg_infinity | -infinity | exact |  |
| ty_datetime | c_timestamp | timestamp | bc | 0044-03-15 12:00:00 BC | changed | "0044-03-15T12:00:00 BC" |
| ty_datetime | c_timestamp | timestamp | min | 4713-01-01 00:00:00 BC | changed | "4713-01-01T00:00:00 BC" |
| ty_datetime | c_timestamp | timestamp | year_10000 | 10000-01-01 00:00:00 | changed | "10000-01-01T00:00:00" |
| ty_datetime | c_timestamp | timestamp | max | 294276-12-31 23:59:59.999999 | changed | "294276-12-31T23:59:59.999999" |
| ty_datetime | c_timestamp | timestamp | dst_gap | 2024-03-10 02:30:00 | changed | "2024-03-10T02:30:00" |
| ty_datetime | c_timestamp | timestamp | dst_ambiguous | 2024-11-03 01:30:00 | changed | "2024-11-03T01:30:00" |
| ty_datetime | c_timestamp | timestamp | leap_day | 2024-02-29 23:59:59.999999 | changed | "2024-02-29T23:59:59.999999" |
| ty_datetime | c_timestamp | timestamp | null | NULL | exact |  |
| ty_datetime | c_timestamptz | timestamptz | microseconds | 2020-01-01 22:04:05.123456-05 | changed | "2020-01-01T22:04:05.123456-05:00" |
| ty_datetime | c_timestamptz | timestamptz | epoch | 1969-12-31 19:00:00-05 | changed | "1969-12-31T19:00:00-05:00" |
| ty_datetime | c_timestamptz | timestamptz | infinity | infinity | exact |  |
| ty_datetime | c_timestamptz | timestamptz | neg_infinity | -infinity | exact |  |
| ty_datetime | c_timestamptz | timestamptz | bc | 0044-03-15 07:03:58-04:56:02 BC | changed | "0044-03-15T07:03:58-04:56:02 BC" |
| ty_datetime | c_timestamptz | timestamptz | year_10000 | 10000-01-01 07:00:00-05 | changed | "10000-01-01T07:00:00-05:00" |
| ty_datetime | c_timestamptz | timestamptz | max | 294276-12-31 18:59:59.999999-05 | changed | "294276-12-31T18:59:59.999999-05:00" |
| ty_datetime | c_timestamptz | timestamptz | dst_spring_before | 2024-03-10 01:59:59.999999-05 | changed | "2024-03-10T01:59:59.999999-05:00" |
| ty_datetime | c_timestamptz | timestamptz | dst_spring_after | 2024-03-10 03:00:00-04 | changed | "2024-03-10T03:00:00-04:00" |
| ty_datetime | c_timestamptz | timestamptz | dst_fall_first_1_30 | 2024-11-03 01:30:00-04 | changed | "2024-11-03T01:30:00-04:00" |
| ty_datetime | c_timestamptz | timestamptz | dst_fall_second_1_30 | 2024-11-03 01:30:00-05 | changed | "2024-11-03T01:30:00-05:00" |
| ty_datetime | c_timestamptz | timestamptz | offset_530_input | 2020-06-15 02:30:00-04 | changed | "2020-06-15T02:30:00-04:00" |
| ty_datetime | c_timestamptz | timestamptz | null | NULL | exact |  |
| ty_datetime | c_interval | interval | composite | 1 year 2 mons 3 days 04:05:06.123456 | exact |  |
| ty_datetime | c_interval | interval | negative | -1 days -02:00:00 | exact |  |
| ty_datetime | c_interval | interval | mixed_sign | 1 mon -1 days | exact |  |
| ty_datetime | c_interval | interval | zero | 00:00:00 | exact |  |
| ty_datetime | c_interval | interval | microsecond | 00:00:00.000001 | exact |  |
| ty_datetime | c_interval | interval | years | 178000000 years | exact |  |
| ty_datetime | c_interval | interval | days | 2147483647 days | exact |  |
| ty_datetime | c_interval | interval | iso8601 | 1 year 2 mons 3 days 04:05:06.5 | exact |  |
| ty_datetime | c_interval | interval | one_day | 1 day | exact |  |
| ty_datetime | c_interval | interval | one_hour | 01:00:00 | exact |  |
| ty_datetime | c_interval | interval | two_days | 2 days | exact |  |
| ty_datetime | c_interval | interval | null | NULL | exact |  |
| ty_network | c_inet | inet | host_in_24 | 192.168.1.5/24 | exact |  |
| ty_network | c_inet | inet | loopback_v6 | ::1 | exact |  |
| ty_network | c_inet | inet | v6_net | 2001:db8::/32 | exact |  |
| ty_network | c_inet | inet | ten | 10.1.2.3 | exact |  |
| ty_network | c_inet | inet | mapped | ::ffff:1.2.3.4 | exact |  |
| ty_network | c_inet | inet | null | NULL | exact |  |
| ty_network | c_cidr | cidr | ten_8 | 10.0.0.0/8 | exact |  |
| ty_network | c_cidr | cidr | net_25 | 192.168.100.128/25 | exact |  |
| ty_network | c_cidr | cidr | v6_32 | 2001:db8::/32 | exact |  |
| ty_network | c_cidr | cidr | default_v6 | ::/0 | exact |  |
| ty_network | c_cidr | cidr | null | NULL | exact |  |
| ty_network | c_macaddr | macaddr | colons | 08:00:2b:01:02:03 | exact |  |
| ty_network | c_macaddr | macaddr | dashes | ff:ff:ff:ff:ff:ff | exact |  |
| ty_network | c_macaddr | macaddr | null | NULL | exact |  |
| ty_network | c_macaddr8 | macaddr8 | eight | 08:00:2b:01:02:03:04:05 | exact |  |
| ty_network | c_macaddr8 | macaddr8 | six_expanded | 08:00:2b:ff:fe:01:02:03 | exact |  |
| ty_network | c_macaddr8 | macaddr8 | null | NULL | exact |  |
| ty_json | c_json | json | key_order | {"b":1,"a":2} | changed | {"b": 1, "a": 2} |
| ty_json | c_json | json | duplicate_keys | {"a":1,"a":2} | changed | {"a": 2} |
| ty_json | c_json | json | nested_nulls | {"a":null,"b":{"c":null,"d":[null]}} | changed | {"a": null, "b": {"c": null, "d": [null]}} |
| ty_json | c_json | json | empty_array | [] | exact |  |
| ty_json | c_json | json | json_null | null | changed | null |
| ty_json | c_json | json | big_number | 12345678901234567890.12345678901234567890 | exact |  |
| ty_json | c_json | json | string | "string" | exact |  |
| ty_json | c_json | json | spaced |  { "spaced" : 1 }  | changed | {"spaced": 1} |
| ty_json | c_json | json | unicode | {"u":"é \\u00e9 \\ud83d\\ude42"} | changed | {"u": "é é 🙂"} |
| ty_json | c_json | json | null | NULL | exact |  |
| ty_json | c_jsonb | jsonb | key_order | {"a": 2, "bb": 1, "ccc": 3} | exact |  |
| ty_json | c_jsonb | jsonb | duplicate_keys | {"a": 2} | exact |  |
| ty_json | c_jsonb | jsonb | nested_nulls | {"a": null, "b": {"c": null, "d": [null]}} | exact |  |
| ty_json | c_jsonb | jsonb | empty_array | [] | exact |  |
| ty_json | c_jsonb | jsonb | json_null | null | changed | null |
| ty_json | c_jsonb | jsonb | big_number | 12345678901234567890.12345678901234567890 | exact |  |
| ty_json | c_jsonb | jsonb | true | true | exact |  |
| ty_json | c_jsonb | jsonb | deep | {"a": {"b": [1, 2, {"c": 3}]}} | exact |  |
| ty_json | c_jsonb | jsonb | pair | {"a": 1, "b": 2} | exact |  |
| ty_json | c_jsonb | jsonb | tag | {"k": "v"} | exact |  |
| ty_json | c_jsonb | jsonb | array_tags | ["x", "y"] | exact |  |
| ty_json | c_jsonb | jsonb | unicode | {"u": "é é 🙂"} | exact |  |
| ty_json | c_jsonb | jsonb | null | NULL | exact |  |
| ty_json | c_jsonpath | jsonpath | filter | $."a"[*]?(@ > 1) | exact |  |
| ty_json | c_jsonpath | jsonpath | root | $ | exact |  |
| ty_json | c_jsonpath | jsonpath | null | NULL | exact |  |
| ty_uuid_xml | c_uuid | uuid | zero | 00000000-0000-0000-0000-000000000000 | exact |  |
| ty_uuid_xml | c_uuid | uuid | v4 | a0eebc99-9c0b-4ef8-bb6d-6bb9bd380a11 | exact |  |
| ty_uuid_xml | c_uuid | uuid | upper | a0eebc99-9c0b-4ef8-bb6d-6bb9bd380a11 | exact |  |
| ty_uuid_xml | c_uuid | uuid | braced_bare | a0eebc99-9c0b-4ef8-bb6d-6bb9bd380a11 | exact |  |
| ty_uuid_xml | c_uuid | uuid | null | NULL | exact |  |
| ty_uuid_xml | c_xml | xml | element | <a b="1">x &amp; y</a> | exact |  |
| ty_uuid_xml | c_xml | xml | document | <r><c/></r> | exact |  |
| ty_uuid_xml | c_xml | xml | comment | <!-- c --> | exact |  |
| ty_uuid_xml | c_xml | xml | null | NULL | exact |  |
| ty_geometric | c_point | point | integers | (1,2) | exact |  |
| ty_geometric | c_point | point | floats | (1.5,-25000000000) | exact |  |
| ty_geometric | c_point | point | tenth | (0.1,0.2) | exact |  |
| ty_geometric | c_point | point | null | NULL | exact |  |
| ty_geometric | c_line | line | abc | {1,2,3} | exact |  |
| ty_geometric | c_line | line | horizontal | {0,-1,5} | exact |  |
| ty_geometric | c_line | line | null | NULL | exact |  |
| ty_geometric | c_lseg | lseg | diagonal | [(0,0),(1,1)] | exact |  |
| ty_geometric | c_lseg | lseg | null | NULL | exact |  |
| ty_geometric | c_box | box | unit | (1,1),(0,0) | exact |  |
| ty_geometric | c_box | box | null | NULL | exact |  |
| ty_geometric | c_path | path | closed | ((0,0),(1,1),(2,0)) | exact |  |
| ty_geometric | c_path | path | open | [(0,0),(1,1)] | exact |  |
| ty_geometric | c_path | path | null | NULL | exact |  |
| ty_geometric | c_polygon | polygon | triangle | ((0,0),(1,1),(1,0)) | exact |  |
| ty_geometric | c_polygon | polygon | null | NULL | exact |  |
| ty_geometric | c_circle | circle | five | <(1,1),5> | exact |  |
| ty_geometric | c_circle | circle | null | NULL | exact |  |
| ty_textsearch | c_tsvector | tsvector | positions | 'a':1 'b':2,3 'c' | exact |  |
| ty_textsearch | c_tsvector | tsvector | lexemes | 'cat':3 'fat':2 'mat':7 'quoted word':1 'sat':4 | exact |  |
| ty_textsearch | c_tsvector | tsvector | english | 'brown':3 'fox':4 'jump':5 'quick':2 | exact |  |
| ty_textsearch | c_tsvector | tsvector | empty |  | exact |  |
| ty_textsearch | c_tsvector | tsvector | rat | 'fat':1 'rat':2 | exact |  |
| ty_textsearch | c_tsvector | tsvector | null | NULL | exact |  |
| ty_textsearch | c_tsquery | tsquery | and | 'fat' & 'rat' | exact |  |
| ty_textsearch | c_tsquery | tsquery | phrase | 'a' <-> 'b' | exact |  |
| ty_textsearch | c_tsquery | tsquery | not_or | !'x' \| 'y' & 'z' | exact |  |
| ty_textsearch | c_tsquery | tsquery | prefix | 'a':* | exact |  |
| ty_textsearch | c_tsquery | tsquery | null | NULL | exact |  |
| ty_textsearch | c_gtsvector | gtsvector | null | NULL | exact |  |
| ty_range | c_int4range | int4range | half_open | [1,10) | exact |  |
| ty_range | c_int4range | int4range | overlapping | [5,15) | exact |  |
| ty_range | c_int4range | int4range | far | [20,30) | exact |  |
| ty_range | c_int4range | int4range | empty | empty | exact |  |
| ty_range | c_int4range | int4range | unbounded | (,) | exact |  |
| ty_range | c_int4range | int4range | open_end | [1,) | exact |  |
| ty_range | c_int4range | int4range | point | [3,4) | exact |  |
| ty_range | c_int4range | int4range | adjacent | [10,12) | exact |  |
| ty_range | c_int4range | int4range | null | NULL | exact |  |
| ty_range | c_int8range | int8range | above_2_53 | [9007199254740993,9223372036854775807) | exact |  |
| ty_range | c_int8range | int8range | null | NULL | exact |  |
| ty_range | c_numrange | numrange | closed | [0.5,1.5] | exact |  |
| ty_range | c_numrange | numrange | open_start | (0,) | exact |  |
| ty_range | c_numrange | numrange | precise | [1.000000000000000000001,2) | exact |  |
| ty_range | c_numrange | numrange | null | NULL | exact |  |
| ty_range | c_tsrange | tsrange | to_infinity | ["2020-01-01 00:00:00.123456",infinity) | exact |  |
| ty_range | c_tsrange | tsrange | open_start | (,"2020-01-01 00:00:00") | exact |  |
| ty_range | c_tsrange | tsrange | null | NULL | exact |  |
| ty_range | c_tstzrange | tstzrange | offsets | ["2019-12-31 19:00:00-05","2020-05-31 14:30:00-04") | exact |  |
| ty_range | c_tstzrange | tstzrange | null | NULL | exact |  |
| ty_range | c_daterange | daterange | to_infinity | [2024-01-01,infinity) | exact |  |
| ty_range | c_daterange | daterange | open_start | (,2024-01-01) | exact |  |
| ty_range | c_daterange | daterange | one_day | [2024-01-01,2024-01-02) | exact |  |
| ty_range | c_daterange | daterange | null | NULL | exact |  |
| ty_multirange | c_int4multirange | int4multirange | two | {[1,3),[5,7)} | exact |  |
| ty_multirange | c_int4multirange | int4multirange | empty | {} | exact |  |
| ty_multirange | c_int4multirange | int4multirange | unbounded | {(,)} | exact |  |
| ty_multirange | c_int4multirange | int4multirange | null | NULL | exact |  |
| ty_multirange | c_int8multirange | int8multirange | above_2_53 | {[9007199254740993,9007199254740995)} | exact |  |
| ty_multirange | c_int8multirange | int8multirange | null | NULL | exact |  |
| ty_multirange | c_nummultirange | nummultirange | two | {[0.5,1.5],[2,3]} | exact |  |
| ty_multirange | c_nummultirange | nummultirange | null | NULL | exact |  |
| ty_multirange | c_tsmultirange | tsmultirange | microseconds | {["2020-01-01 00:00:00.123456","2020-01-02 00:00:00")} | exact |  |
| ty_multirange | c_tsmultirange | tsmultirange | null | NULL | exact |  |
| ty_multirange | c_tstzmultirange | tstzmultirange | offsets | {["2019-12-31 19:00:00-05","2020-01-01 13:30:00-05")} | exact |  |
| ty_multirange | c_tstzmultirange | tstzmultirange | null | NULL | exact |  |
| ty_multirange | c_datemultirange | datemultirange | two | {[2024-01-01,2024-01-05),[2024-02-01,2024-02-03)} | exact |  |
| ty_multirange | c_datemultirange | datemultirange | null | NULL | exact |  |
| ty_system | c_aclitem | aclitem | grant | provisa=arwdDxt/provisa | exact |  |
| ty_system | c_aclitem | aclitem | null | NULL | exact |  |
| ty_system | c_int2vector | int2vector | three | 1 2 3 | changed | [1, 2, 3] |
| ty_system | c_int2vector | int2vector | empty |  | changed | [] |
| ty_system | c_int2vector | int2vector | null | NULL | exact |  |
| ty_system | c_oidvector | oidvector | three | 1 2 3 | changed | ["1", "2", "3"] |
| ty_system | c_oidvector | oidvector | empty |  | changed | [] |
| ty_system | c_oidvector | oidvector | null | NULL | exact |  |
| ty_system | c_tid | tid | first | (0,1) | exact |  |
| ty_system | c_tid | tid | max | (4294967295,65535) | exact |  |
| ty_system | c_tid | tid | null | NULL | exact |  |
| ty_system | c_pg_lsn | pg_lsn | mixed | 16/B374D848 | exact |  |
| ty_system | c_pg_lsn | pg_lsn | zero | 0/0 | exact |  |
| ty_system | c_pg_lsn | pg_lsn | max | FFFFFFFF/FFFFFFFF | exact |  |
| ty_system | c_pg_lsn | pg_lsn | null | NULL | exact |  |
| ty_system | c_pg_snapshot | pg_snapshot | running | 10:20:10,14,15 | exact |  |
| ty_system | c_pg_snapshot | pg_snapshot | none | 1:1: | exact |  |
| ty_system | c_pg_snapshot | pg_snapshot | null | NULL | exact |  |
| ty_system | c_txid_snapshot | txid_snapshot | running | 10:20:10,14,15 | exact |  |
| ty_system | c_txid_snapshot | txid_snapshot | null | NULL | exact |  |
| ty_system | c_refcursor | refcursor | named | cursor_1 | exact |  |
| ty_system | c_refcursor | refcursor | empty |  | exact |  |
| ty_system | c_refcursor | refcursor | null | NULL | exact |  |
| ty_system | c_regclass | regclass | catalog | pg_class | exact |  |
| ty_system | c_regclass | regclass | null | NULL | exact |  |
| ty_system | c_regcollation | regcollation | default | "default" | exact |  |
| ty_system | c_regcollation | regcollation | null | NULL | exact |  |
| ty_system | c_regconfig | regconfig | english | english | exact |  |
| ty_system | c_regconfig | regconfig | null | NULL | exact |  |
| ty_system | c_regdictionary | regdictionary | simple | simple | exact |  |
| ty_system | c_regdictionary | regdictionary | null | NULL | exact |  |
| ty_system | c_regnamespace | regnamespace | catalog | pg_catalog | exact |  |
| ty_system | c_regnamespace | regnamespace | null | NULL | exact |  |
| ty_system | c_regoper | regoper | cube_root | \|\|/ | exact |  |
| ty_system | c_regoper | regoper | null | NULL | exact |  |
| ty_system | c_regoperator | regoperator | plus | +(integer,integer) | exact |  |
| ty_system | c_regoperator | regoperator | null | NULL | exact |  |
| ty_system | c_regproc | regproc | now | now | exact |  |
| ty_system | c_regproc | regproc | null | NULL | exact |  |
| ty_system | c_regprocedure | regprocedure | now | now() | exact |  |
| ty_system | c_regprocedure | regprocedure | null | NULL | exact |  |
| ty_system | c_regrole | regrole | current | provisa | exact |  |
| ty_system | c_regrole | regrole | null | NULL | exact |  |
| ty_system | c_regtype | regtype | integer | integer | exact |  |
| ty_system | c_regtype | regtype | null | NULL | exact |  |
| ty_system | c_pg_node_tree | pg_node_tree | null | NULL | exact |  |
| ty_system | c_pg_ndistinct | pg_ndistinct | null | NULL | exact |  |
| ty_system | c_pg_dependencies | pg_dependencies | null | NULL | exact |  |
| ty_system | c_pg_mcv_list | pg_mcv_list | null | NULL | exact |  |
| ty_system | c_pg_brin_bloom_summary | pg_brin_bloom_summary | null | NULL | exact |  |
| ty_system | c_pg_brin_minmax_multi_summary | pg_brin_minmax_multi_summary | null | NULL | exact |  |
| ty_enum | c_enum | bench_mood | plain | sad | exact |  |
| ty_enum | c_enum | bench_mood | comma | a,b | exact |  |
| ty_enum | c_enum | bench_mood | quote | quo"te | exact |  |
| ty_enum | c_enum | bench_mood | space | with space | exact |  |
| ty_enum | c_enum | bench_mood | braces | {br} | exact |  |
| ty_enum | c_enum | bench_mood | null | NULL | exact |  |
| ty_composite | c_pair | bench_pair | plain | (1,x) | changed | {"a": 1, "b": "x"} |
| ty_composite | c_pair | bench_pair | null_field_and_punctuation | (,"a,b ""q"" (p)") | changed | {"a": null, "b": "a,b \\"q\\" (p)"} |
| ty_composite | c_pair | bench_pair | all_null_fields | (,) | changed | {"a": null, "b": null} |
| ty_composite | c_pair | bench_pair | null | NULL | exact |  |
| ty_composite | c_nest | bench_nest | nested | ("(1,x)","{a,""b,c""}","2020-01-01 22:04:05.123456-05") | changed | {"p": {"a": 1, "b": "x"}, "tags": ["a", "b,c"], "ts": "2020-01-01T22:04:05.123456-05:00"} |
| ty_composite | c_nest | bench_nest | null | NULL | exact |  |
| ty_domain | c_posint | bench_posint | max | 2147483647 | exact |  |
| ty_domain | c_posint | bench_posint | one | 1 | exact |  |
| ty_domain | c_posint | bench_posint | null | NULL | exact |  |
| ty_domain | c_code | bench_code | letters | ABC | exact |  |
| ty_domain | c_code | bench_code | null | NULL | exact |  |
| ty_domain | c_price | bench_price | cents | 12.30 | exact |  |
| ty_domain | c_price | bench_price | big | 9999999999.99 | exact |  |
| ty_domain | c_price | bench_price | null | NULL | exact |  |
| ty_domain | c_instant | bench_instant | microseconds | 2020-01-01 22:04:05.123456-05 | changed | "2020-01-01T22:04:05.123456-05:00" |
| ty_domain | c_instant | bench_instant | infinity | infinity | exact |  |
| ty_domain | c_instant | bench_instant | null | NULL | exact |  |
| ty_domain | c_doc | bench_doc | object | {"a": null, "b": 1} | exact |  |
| ty_domain | c_doc | bench_doc | null | NULL | exact |  |
| ty_array | c_int4_arr | _int4 | empty | {} | exact |  |
| ty_array | c_int4_arr | _int4 | three | {1,2,3} | exact |  |
| ty_array | c_int4_arr | _int4 | null_element | {1,NULL,3} | exact |  |
| ty_array | c_int4_arr | _int4 | only_null | {NULL} | exact |  |
| ty_array | c_int4_arr | _int4 | two_d | {{1,2},{3,4}} | exact |  |
| ty_array | c_int4_arr | _int4 | two_by_three | {{1,2,3},{4,5,6}} | exact |  |
| ty_array | c_int4_arr | _int4 | lower_bound_2 | [2:3]={5,6} | changed | [5, 6] (lower bound not carried, by design) |
| ty_array | c_int4_arr | _int4 | lower_bound_0_2d | [0:1][0:1]={{1,2},{3,4}} | changed | [[1, 2], [3, 4]] (lower bound not carried, by design) |
| ty_array | c_int4_arr | _int4 | overlap_probe | {3,4,5} | exact |  |
| ty_array | c_int4_arr | _int4 | null | NULL | exact |  |
| ty_array | c_int8_arr | _int8 | above_2_53 | {9007199254740993,-9223372036854775808} | exact |  |
| ty_array | c_int8_arr | _int8 | null | NULL | exact |  |
| ty_array | c_text_arr | _text | empty | {} | exact |  |
| ty_array | c_text_arr | _text | plain | {a,b} | exact |  |
| ty_array | c_text_arr | _text | punctuation | {"a,b","with \\"quotes\\"","{braces}","back\\\\slash"," lead ","","NULL",NULL} | exact |  |
| ty_array | c_text_arr | _text | two_d | {{a,b},{c,d}} | exact |  |
| ty_array | c_text_arr | _text | lower_bound_3 | [3:4]={x,y} | changed | ["x", "y"] (lower bound not carried, by design) |
| ty_array | c_text_arr | _text | null | NULL | exact |  |
| ty_array | c_timestamptz_arr | _timestamptz | empty | {} | exact |  |
| ty_array | c_timestamptz_arr | _timestamptz | edges | {"2020-01-01 22:04:05.123456-05",infinity,-infinity,NULL} | changed | ["2020-01-01T22:04:05.123456-05:00", "infinity", "-infinity", null] |
| ty_array | c_timestamptz_arr | _timestamptz | dst | {"2024-03-10 01:59:59.999999-05","2024-11-03 01:00:00-05"} | changed | ["2024-03-10T01:59:59.999999-05:00", "2024-11-03T01:00:00-05:00"] |
| ty_array | c_timestamptz_arr | _timestamptz | null | NULL | exact |  |
| ty_array | c_timestamp_arr | _timestamp | edges | {"2020-01-02 03:04:05.123456",infinity,NULL} | changed | ["2020-01-02T03:04:05.123456", "infinity", null] |
| ty_array | c_timestamp_arr | _timestamp | null | NULL | exact |  |
| ty_array | c_date_arr | _date | edges | {2024-02-29,infinity,"0044-03-15 BC",NULL} | exact |  |
| ty_array | c_date_arr | _date | null | NULL | exact |  |
| ty_array | c_jsonb_arr | _jsonb | empty | {} | exact |  |
| ty_array | c_jsonb_arr | _jsonb | mixed | {"{\\"a\\": 1}","null",NULL,"[1, 2]"} | changed | [{"a": 1}, null, null, [1, 2]] |
| ty_array | c_jsonb_arr | _jsonb | null | NULL | exact |  |
| ty_array | c_json_arr | _json | mixed | {"{\\"b\\":1,\\"a\\":2}","null",NULL} | changed | [{"b": 1, "a": 2}, null, null] |
| ty_array | c_json_arr | _json | null | NULL | exact |  |
| ty_array | c_numeric_arr | _numeric | edges | {1.10,NaN,Infinity,123456789012345678901234567890.123456789012345678901234567890,NULL} | exact |  |
| ty_array | c_numeric_arr | _numeric | null | NULL | exact |  |
| ty_array | c_float8_arr | _float8 | edges | {NaN,Infinity,-Infinity,0.1,NULL} | exact |  |
| ty_array | c_float8_arr | _float8 | null | NULL | exact |  |
| ty_array | c_enum_arr | _bench_mood | empty | {} | exact |  |
| ty_array | c_enum_arr | _bench_mood | labels | {sad,"a,b","quo\\"te","{br}",NULL} | exact |  |
| ty_array | c_enum_arr | _bench_mood | null | NULL | exact |  |
| ty_array | c_bool_arr | _bool | mixed | {t,f,NULL} | exact |  |
| ty_array | c_bool_arr | _bool | null | NULL | exact |  |
| ty_array | c_bytea_arr | _bytea | mixed | {"\\\\xdead","\\\\x",NULL} | exact |  |
| ty_array | c_bytea_arr | _bytea | null | NULL | exact |  |
| ty_array | c_uuid_arr | _uuid | two | {a0eebc99-9c0b-4ef8-bb6d-6bb9bd380a11,NULL} | exact |  |
| ty_array | c_uuid_arr | _uuid | null | NULL | exact |  |
| ty_array | c_interval_arr | _interval | mixed | {"1 year 2 mons 3 days 04:05:06.123456","-1 days",NULL} | exact |  |
| ty_array | c_interval_arr | _interval | null | NULL | exact |  |
| ty_array | c_inet_arr | _inet | mixed | {192.168.1.5/24,::1,NULL} | exact |  |
| ty_array | c_inet_arr | _inet | null | NULL | exact |  |
| ty_array | c_pair_arr | _bench_pair | mixed | {"(1,x)","(,\\"a,b\\")",NULL} | changed | [{"a": 1, "b": "x"}, {"a": null, "b": "a,b"}, null] |
| ty_array | c_pair_arr | _bench_pair | null | NULL | exact |  |
| ty_array | c_range_arr | _int4range | mixed | {"[1,3)",empty,NULL} | exact |  |
| ty_array | c_range_arr | _int4range | null | NULL | exact |  |
| ty_array_each | a_bool | _bool | first_and_null | {t,NULL} | exact |  |
| ty_array_each | a_bool | _bool | empty | {} | exact |  |
| ty_array_each | a_bool | _bool | null | NULL | exact |  |
| ty_array_each | a_int2 | _int2 | first_and_null | {32767,NULL} | exact |  |
| ty_array_each | a_int2 | _int2 | empty | {} | exact |  |
| ty_array_each | a_int2 | _int2 | null | NULL | exact |  |
| ty_array_each | a_int4 | _int4 | first_and_null | {2147483647,NULL} | exact |  |
| ty_array_each | a_int4 | _int4 | empty | {} | exact |  |
| ty_array_each | a_int4 | _int4 | null | NULL | exact |  |
| ty_array_each | a_int8 | _int8 | first_and_null | {9007199254740993,NULL} | exact |  |
| ty_array_each | a_int8 | _int8 | empty | {} | exact |  |
| ty_array_each | a_int8 | _int8 | null | NULL | exact |  |
| ty_array_each | a_oid | _oid | first_and_null | {4294967295,NULL} | exact |  |
| ty_array_each | a_oid | _oid | empty | {} | exact |  |
| ty_array_each | a_oid | _oid | null | NULL | exact |  |
| ty_array_each | a_xid | _xid | first_and_null | {4294967295,NULL} | exact |  |
| ty_array_each | a_xid | _xid | empty | {} | exact |  |
| ty_array_each | a_xid | _xid | null | NULL | exact |  |
| ty_array_each | a_xid8 | _xid8 | first_and_null | {18446744073709551615,NULL} | exact |  |
| ty_array_each | a_xid8 | _xid8 | empty | {} | exact |  |
| ty_array_each | a_xid8 | _xid8 | null | NULL | exact |  |
| ty_array_each | a_cid | _cid | first_and_null | {4294967295,NULL} | exact |  |
| ty_array_each | a_cid | _cid | empty | {} | exact |  |
| ty_array_each | a_cid | _cid | null | NULL | exact |  |
| ty_array_each | a_float4 | _float4 | first_and_null | {NaN,NULL} | exact |  |
| ty_array_each | a_float4 | _float4 | empty | {} | exact |  |
| ty_array_each | a_float4 | _float4 | null | NULL | exact |  |
| ty_array_each | a_float8 | _float8 | first_and_null | {NaN,NULL} | exact |  |
| ty_array_each | a_float8 | _float8 | empty | {} | exact |  |
| ty_array_each | a_float8 | _float8 | null | NULL | exact |  |
| ty_array_each | a_numeric | _numeric | first_and_null | {NaN,NULL} | exact |  |
| ty_array_each | a_numeric | _numeric | empty | {} | exact |  |
| ty_array_each | a_numeric | _numeric | null | NULL | exact |  |
| ty_array_each | a_numeric_20_5 | _numeric | first_and_null | {12345678901234.56789,NULL} | exact |  |
| ty_array_each | a_numeric_20_5 | _numeric | empty | {} | exact |  |
| ty_array_each | a_numeric_20_5 | _numeric | null | NULL | exact |  |
| ty_array_each | a_money | _money | first_and_null | {"$1,234.56",NULL} | exact |  |
| ty_array_each | a_money | _money | empty | {} | exact |  |
| ty_array_each | a_money | _money | null | NULL | exact |  |
| ty_array_each | a_text | _text | first_and_null | {"",NULL} | exact |  |
| ty_array_each | a_text | _text | empty | {} | exact |  |
| ty_array_each | a_text | _text | null | NULL | exact |  |
| ty_array_each | a_varchar | _varchar | first_and_null | {abc,NULL} | exact |  |
| ty_array_each | a_varchar | _varchar | empty | {} | exact |  |
| ty_array_each | a_varchar | _varchar | null | NULL | exact |  |
| ty_array_each | a_varchar_10 | _varchar | first_and_null | {exactly10!,NULL} | exact |  |
| ty_array_each | a_varchar_10 | _varchar | empty | {} | exact |  |
| ty_array_each | a_varchar_10 | _varchar | null | NULL | exact |  |
| ty_array_each | a_bpchar | _bpchar | first_and_null | {"ab   ",NULL} | exact |  |
| ty_array_each | a_bpchar | _bpchar | empty | {} | exact |  |
| ty_array_each | a_bpchar | _bpchar | null | NULL | exact |  |
| ty_array_each | a_char | _char | first_and_null | {a,NULL} | exact |  |
| ty_array_each | a_char | _char | empty | {} | exact |  |
| ty_array_each | a_char | _char | null | NULL | exact |  |
| ty_array_each | a_name | _name | first_and_null | {pg_class,NULL} | exact |  |
| ty_array_each | a_name | _name | empty | {} | exact |  |
| ty_array_each | a_name | _name | null | NULL | exact |  |
| ty_array_each | a_bytea | _bytea | first_and_null | {"\\\\xdeadbeef",NULL} | exact |  |
| ty_array_each | a_bytea | _bytea | empty | {} | exact |  |
| ty_array_each | a_bytea | _bytea | null | NULL | exact |  |
| ty_array_each | a_bit | _bit | first_and_null | {10101010,NULL} | exact |  |
| ty_array_each | a_bit | _bit | empty | {} | exact |  |
| ty_array_each | a_bit | _bit | null | NULL | exact |  |
| ty_array_each | a_varbit | _varbit | first_and_null | {101,NULL} | exact |  |
| ty_array_each | a_varbit | _varbit | empty | {} | exact |  |
| ty_array_each | a_varbit | _varbit | null | NULL | exact |  |
| ty_array_each | a_date | _date | first_and_null | {2024-02-29,NULL} | exact |  |
| ty_array_each | a_date | _date | empty | {} | exact |  |
| ty_array_each | a_date | _date | null | NULL | exact |  |
| ty_array_each | a_time | _time | first_and_null | {00:00:00,NULL} | exact |  |
| ty_array_each | a_time | _time | empty | {} | exact |  |
| ty_array_each | a_time | _time | null | NULL | exact |  |
| ty_array_each | a_timetz | _timetz | first_and_null | {12:34:56.123456+05:30,NULL} | exact |  |
| ty_array_each | a_timetz | _timetz | empty | {} | exact |  |
| ty_array_each | a_timetz | _timetz | null | NULL | exact |  |
| ty_array_each | a_timestamp | _timestamp | first_and_null | {"2020-01-02 03:04:05.123456",NULL} | changed | ["2020-01-02T03:04:05.123456", null] |
| ty_array_each | a_timestamp | _timestamp | empty | {} | exact |  |
| ty_array_each | a_timestamp | _timestamp | null | NULL | exact |  |
| ty_array_each | a_timestamptz | _timestamptz | first_and_null | {"2020-01-01 22:04:05.123456-05",NULL} | changed | ["2020-01-01T22:04:05.123456-05:00", null] |
| ty_array_each | a_timestamptz | _timestamptz | empty | {} | exact |  |
| ty_array_each | a_timestamptz | _timestamptz | null | NULL | exact |  |
| ty_array_each | a_interval | _interval | first_and_null | {"1 year 2 mons 3 days 04:05:06.123456",NULL} | exact |  |
| ty_array_each | a_interval | _interval | empty | {} | exact |  |
| ty_array_each | a_interval | _interval | null | NULL | exact |  |
| ty_array_each | a_inet | _inet | first_and_null | {192.168.1.5/24,NULL} | exact |  |
| ty_array_each | a_inet | _inet | empty | {} | exact |  |
| ty_array_each | a_inet | _inet | null | NULL | exact |  |
| ty_array_each | a_cidr | _cidr | first_and_null | {10.0.0.0/8,NULL} | exact |  |
| ty_array_each | a_cidr | _cidr | empty | {} | exact |  |
| ty_array_each | a_cidr | _cidr | null | NULL | exact |  |
| ty_array_each | a_macaddr | _macaddr | first_and_null | {08:00:2b:01:02:03,NULL} | exact |  |
| ty_array_each | a_macaddr | _macaddr | empty | {} | exact |  |
| ty_array_each | a_macaddr | _macaddr | null | NULL | exact |  |
| ty_array_each | a_macaddr8 | _macaddr8 | first_and_null | {08:00:2b:01:02:03:04:05,NULL} | exact |  |
| ty_array_each | a_macaddr8 | _macaddr8 | empty | {} | exact |  |
| ty_array_each | a_macaddr8 | _macaddr8 | null | NULL | exact |  |
| ty_array_each | a_json | _json | first_and_null | {"{\\"b\\":1,\\"a\\":2}",NULL} | changed | [{"b": 1, "a": 2}, null] |
| ty_array_each | a_json | _json | empty | {} | exact |  |
| ty_array_each | a_json | _json | null | NULL | exact |  |
| ty_array_each | a_jsonb | _jsonb | first_and_null | {"{\\"a\\": 2, \\"bb\\": 1, \\"ccc\\": 3}",NULL} | exact |  |
| ty_array_each | a_jsonb | _jsonb | empty | {} | exact |  |
| ty_array_each | a_jsonb | _jsonb | null | NULL | exact |  |
| ty_array_each | a_jsonpath | _jsonpath | first_and_null | {"$.\\"a\\"[*]?(@ > 1)",NULL} | exact |  |
| ty_array_each | a_jsonpath | _jsonpath | empty | {} | exact |  |
| ty_array_each | a_jsonpath | _jsonpath | null | NULL | exact |  |
| ty_array_each | a_uuid | _uuid | first_and_null | {00000000-0000-0000-0000-000000000000,NULL} | exact |  |
| ty_array_each | a_uuid | _uuid | empty | {} | exact |  |
| ty_array_each | a_uuid | _uuid | null | NULL | exact |  |
| ty_array_each | a_xml | _xml | first_and_null | {"<a b=\\"1\\">x &amp; y</a>",NULL} | exact |  |
| ty_array_each | a_xml | _xml | empty | {} | exact |  |
| ty_array_each | a_xml | _xml | null | NULL | exact |  |
| ty_array_each | a_point | _point | first_and_null | {"(1,2)",NULL} | exact |  |
| ty_array_each | a_point | _point | empty | {} | exact |  |
| ty_array_each | a_point | _point | null | NULL | exact |  |
| ty_array_each | a_line | _line | first_and_null | {"{1,2,3}",NULL} | exact |  |
| ty_array_each | a_line | _line | empty | {} | exact |  |
| ty_array_each | a_line | _line | null | NULL | exact |  |
| ty_array_each | a_lseg | _lseg | first_and_null | {"[(0,0),(1,1)]",NULL} | exact |  |
| ty_array_each | a_lseg | _lseg | empty | {} | exact |  |
| ty_array_each | a_lseg | _lseg | null | NULL | exact |  |
| ty_array_each | a_box | _box | first_and_null | {(1,1),(0,0);NULL} | exact |  |
| ty_array_each | a_box | _box | empty | {} | exact |  |
| ty_array_each | a_box | _box | null | NULL | exact |  |
| ty_array_each | a_path | _path | first_and_null | {"((0,0),(1,1),(2,0))",NULL} | exact |  |
| ty_array_each | a_path | _path | empty | {} | exact |  |
| ty_array_each | a_path | _path | null | NULL | exact |  |
| ty_array_each | a_polygon | _polygon | first_and_null | {"((0,0),(1,1),(1,0))",NULL} | exact |  |
| ty_array_each | a_polygon | _polygon | empty | {} | exact |  |
| ty_array_each | a_polygon | _polygon | null | NULL | exact |  |
| ty_array_each | a_circle | _circle | first_and_null | {"<(1,1),5>",NULL} | exact |  |
| ty_array_each | a_circle | _circle | empty | {} | exact |  |
| ty_array_each | a_circle | _circle | null | NULL | exact |  |
| ty_array_each | a_tsvector | _tsvector | first_and_null | {"'a':1 'b':2,3 'c'",NULL} | exact |  |
| ty_array_each | a_tsvector | _tsvector | empty | {} | exact |  |
| ty_array_each | a_tsvector | _tsvector | null | NULL | exact |  |
| ty_array_each | a_tsquery | _tsquery | first_and_null | {"'fat' & 'rat'",NULL} | exact |  |
| ty_array_each | a_tsquery | _tsquery | empty | {} | exact |  |
| ty_array_each | a_tsquery | _tsquery | null | NULL | exact |  |
| ty_array_each | a_gtsvector | _gtsvector | first_and_null | {NULL,NULL} | exact |  |
| ty_array_each | a_gtsvector | _gtsvector | empty | {} | exact |  |
| ty_array_each | a_gtsvector | _gtsvector | null | NULL | exact |  |
| ty_array_each | a_int4range | _int4range | first_and_null | {"[1,10)",NULL} | exact |  |
| ty_array_each | a_int4range | _int4range | empty | {} | exact |  |
| ty_array_each | a_int4range | _int4range | null | NULL | exact |  |
| ty_array_each | a_int8range | _int8range | first_and_null | {"[9007199254740993,9223372036854775807)",NULL} | exact |  |
| ty_array_each | a_int8range | _int8range | empty | {} | exact |  |
| ty_array_each | a_int8range | _int8range | null | NULL | exact |  |
| ty_array_each | a_numrange | _numrange | first_and_null | {"[0.5,1.5]",NULL} | exact |  |
| ty_array_each | a_numrange | _numrange | empty | {} | exact |  |
| ty_array_each | a_numrange | _numrange | null | NULL | exact |  |
| ty_array_each | a_tsrange | _tsrange | first_and_null | {"[\\"2020-01-01 00:00:00.123456\\",infinity)",NULL} | exact |  |
| ty_array_each | a_tsrange | _tsrange | empty | {} | exact |  |
| ty_array_each | a_tsrange | _tsrange | null | NULL | exact |  |
| ty_array_each | a_tstzrange | _tstzrange | first_and_null | {"[\\"2019-12-31 19:00:00-05\\",\\"2020-05-31 14:30:00-04\\")",NULL} | exact |  |
| ty_array_each | a_tstzrange | _tstzrange | empty | {} | exact |  |
| ty_array_each | a_tstzrange | _tstzrange | null | NULL | exact |  |
| ty_array_each | a_daterange | _daterange | first_and_null | {"[2024-01-01,infinity)",NULL} | exact |  |
| ty_array_each | a_daterange | _daterange | empty | {} | exact |  |
| ty_array_each | a_daterange | _daterange | null | NULL | exact |  |
| ty_array_each | a_int4multirange | _int4multirange | first_and_null | {"{[1,3),[5,7)}",NULL} | exact |  |
| ty_array_each | a_int4multirange | _int4multirange | empty | {} | exact |  |
| ty_array_each | a_int4multirange | _int4multirange | null | NULL | exact |  |
| ty_array_each | a_int8multirange | _int8multirange | first_and_null | {"{[9007199254740993,9007199254740995)}",NULL} | exact |  |
| ty_array_each | a_int8multirange | _int8multirange | empty | {} | exact |  |
| ty_array_each | a_int8multirange | _int8multirange | null | NULL | exact |  |
| ty_array_each | a_nummultirange | _nummultirange | first_and_null | {"{[0.5,1.5],[2,3]}",NULL} | exact |  |
| ty_array_each | a_nummultirange | _nummultirange | empty | {} | exact |  |
| ty_array_each | a_nummultirange | _nummultirange | null | NULL | exact |  |
| ty_array_each | a_tsmultirange | _tsmultirange | first_and_null | {"{[\\"2020-01-01 00:00:00.123456\\",\\"2020-01-02 00:00:00\\")}",NULL} | exact |  |
| ty_array_each | a_tsmultirange | _tsmultirange | empty | {} | exact |  |
| ty_array_each | a_tsmultirange | _tsmultirange | null | NULL | exact |  |
| ty_array_each | a_tstzmultirange | _tstzmultirange | first_and_null | {"{[\\"2019-12-31 19:00:00-05\\",\\"2020-01-01 13:30:00-05\\")}",NULL} | exact |  |
| ty_array_each | a_tstzmultirange | _tstzmultirange | empty | {} | exact |  |
| ty_array_each | a_tstzmultirange | _tstzmultirange | null | NULL | exact |  |
| ty_array_each | a_datemultirange | _datemultirange | first_and_null | {"{[2024-01-01,2024-01-05),[2024-02-01,2024-02-03)}",NULL} | exact |  |
| ty_array_each | a_datemultirange | _datemultirange | empty | {} | exact |  |
| ty_array_each | a_datemultirange | _datemultirange | null | NULL | exact |  |
| ty_array_each | a_aclitem | _aclitem | first_and_null | {provisa=arwdDxt/provisa,NULL} | exact |  |
| ty_array_each | a_aclitem | _aclitem | empty | {} | exact |  |
| ty_array_each | a_aclitem | _aclitem | null | NULL | exact |  |
| ty_array_each | a_tid | _tid | first_and_null | {"(0,1)",NULL} | exact |  |
| ty_array_each | a_tid | _tid | empty | {} | exact |  |
| ty_array_each | a_tid | _tid | null | NULL | exact |  |
| ty_array_each | a_pg_lsn | _pg_lsn | first_and_null | {16/B374D848,NULL} | exact |  |
| ty_array_each | a_pg_lsn | _pg_lsn | empty | {} | exact |  |
| ty_array_each | a_pg_lsn | _pg_lsn | null | NULL | exact |  |
| ty_array_each | a_pg_snapshot | _pg_snapshot | first_and_null | {"10:20:10,14,15",NULL} | exact |  |
| ty_array_each | a_pg_snapshot | _pg_snapshot | empty | {} | exact |  |
| ty_array_each | a_pg_snapshot | _pg_snapshot | null | NULL | exact |  |
| ty_array_each | a_txid_snapshot | _txid_snapshot | first_and_null | {"10:20:10,14,15",NULL} | exact |  |
| ty_array_each | a_txid_snapshot | _txid_snapshot | empty | {} | exact |  |
| ty_array_each | a_txid_snapshot | _txid_snapshot | null | NULL | exact |  |
| ty_array_each | a_refcursor | _refcursor | first_and_null | {cursor_1,NULL} | exact |  |
| ty_array_each | a_refcursor | _refcursor | empty | {} | exact |  |
| ty_array_each | a_refcursor | _refcursor | null | NULL | exact |  |
| ty_array_each | a_regclass | _regclass | first_and_null | {pg_class,NULL} | exact |  |
| ty_array_each | a_regclass | _regclass | empty | {} | exact |  |
| ty_array_each | a_regclass | _regclass | null | NULL | exact |  |
| ty_array_each | a_regcollation | _regcollation | first_and_null | {"\\"default\\"",NULL} | exact |  |
| ty_array_each | a_regcollation | _regcollation | empty | {} | exact |  |
| ty_array_each | a_regcollation | _regcollation | null | NULL | exact |  |
| ty_array_each | a_regconfig | _regconfig | first_and_null | {english,NULL} | exact |  |
| ty_array_each | a_regconfig | _regconfig | empty | {} | exact |  |
| ty_array_each | a_regconfig | _regconfig | null | NULL | exact |  |
| ty_array_each | a_regdictionary | _regdictionary | first_and_null | {simple,NULL} | exact |  |
| ty_array_each | a_regdictionary | _regdictionary | empty | {} | exact |  |
| ty_array_each | a_regdictionary | _regdictionary | null | NULL | exact |  |
| ty_array_each | a_regnamespace | _regnamespace | first_and_null | {pg_catalog,NULL} | exact |  |
| ty_array_each | a_regnamespace | _regnamespace | empty | {} | exact |  |
| ty_array_each | a_regnamespace | _regnamespace | null | NULL | exact |  |
| ty_array_each | a_regoper | _regoper | first_and_null | {\|\|/,NULL} | exact |  |
| ty_array_each | a_regoper | _regoper | empty | {} | exact |  |
| ty_array_each | a_regoper | _regoper | null | NULL | exact |  |
| ty_array_each | a_regoperator | _regoperator | first_and_null | {"+(integer,integer)",NULL} | exact |  |
| ty_array_each | a_regoperator | _regoperator | empty | {} | exact |  |
| ty_array_each | a_regoperator | _regoperator | null | NULL | exact |  |
| ty_array_each | a_regproc | _regproc | first_and_null | {now,NULL} | exact |  |
| ty_array_each | a_regproc | _regproc | empty | {} | exact |  |
| ty_array_each | a_regproc | _regproc | null | NULL | exact |  |
| ty_array_each | a_regprocedure | _regprocedure | first_and_null | {now(),NULL} | exact |  |
| ty_array_each | a_regprocedure | _regprocedure | empty | {} | exact |  |
| ty_array_each | a_regprocedure | _regprocedure | null | NULL | exact |  |
| ty_array_each | a_regrole | _regrole | first_and_null | {provisa,NULL} | exact |  |
| ty_array_each | a_regrole | _regrole | empty | {} | exact |  |
| ty_array_each | a_regrole | _regrole | null | NULL | exact |  |
| ty_array_each | a_regtype | _regtype | first_and_null | {integer,NULL} | exact |  |
| ty_array_each | a_regtype | _regtype | empty | {} | exact |  |
| ty_array_each | a_regtype | _regtype | null | NULL | exact |  |
| ty_array_each | a_enum | _bench_mood | first_and_null | {sad,NULL} | exact |  |
| ty_array_each | a_enum | _bench_mood | empty | {} | exact |  |
| ty_array_each | a_enum | _bench_mood | null | NULL | exact |  |
| ty_array_each | a_pair | _bench_pair | first_and_null | {"(1,x)",NULL} | changed | [{"a": 1, "b": "x"}, null] |
| ty_array_each | a_pair | _bench_pair | empty | {} | exact |  |
| ty_array_each | a_pair | _bench_pair | null | NULL | exact |  |
| ty_array_each | a_nest | _bench_nest | first_and_null | {"(\\"(1,x)\\",\\"{a,\\"\\"b,c\\"\\"}\\",\\"2020-01-01 22:04:05.123456-05\\")",NULL} | changed | [{"p": {"a": 1, "b": "x"}, "tags": ["a", "b,c"], "ts": "2020-01-01T22:04:05.123456-05:00"}, null] |
| ty_array_each | a_nest | _bench_nest | empty | {} | exact |  |
| ty_array_each | a_nest | _bench_nest | null | NULL | exact |  |
| ty_array_each | a_posint | _bench_posint | first_and_null | {2147483647,NULL} | exact |  |
| ty_array_each | a_posint | _bench_posint | empty | {} | exact |  |
| ty_array_each | a_posint | _bench_posint | null | NULL | exact |  |
| ty_array_each | a_code | _bench_code | first_and_null | {ABC,NULL} | exact |  |
| ty_array_each | a_code | _bench_code | empty | {} | exact |  |
| ty_array_each | a_code | _bench_code | null | NULL | exact |  |
| ty_array_each | a_price | _bench_price | first_and_null | {12.30,NULL} | exact |  |
| ty_array_each | a_price | _bench_price | empty | {} | exact |  |
| ty_array_each | a_price | _bench_price | null | NULL | exact |  |
| ty_array_each | a_instant | _bench_instant | first_and_null | {"2020-01-01 22:04:05.123456-05",NULL} | changed | ["2020-01-01T22:04:05.123456-05:00", null] |
| ty_array_each | a_instant | _bench_instant | empty | {} | exact |  |
| ty_array_each | a_instant | _bench_instant | null | NULL | exact |  |
| ty_array_each | a_doc | _bench_doc | first_and_null | {"{\\"a\\": null, \\"b\\": 1}",NULL} | exact |  |
| ty_array_each | a_doc | _bench_doc | empty | {} | exact |  |
| ty_array_each | a_doc | _bench_doc | null | NULL | exact |  |

#### Filters

##### Equality on each type: 91 exact, 0 wrong rows, 12 not expressible

| case | filter | grade | detail |
|---|---|---|---|
| eq:ty_integer.c_bool | c_bool = t | exact |  |
| eq:ty_integer.c_int2 | c_int2 = 32767 | exact |  |
| eq:ty_integer.c_int4 | c_int4 = 2147483647 | exact |  |
| eq:ty_integer.c_int8 | c_int8 = 9007199254740993 | exact |  |
| eq:ty_integer.c_oid | c_oid = 4294967295 | exact |  |
| eq:ty_integer.c_xid | c_xid = 4294967295 | exact |  |
| eq:ty_integer.c_xid8 | c_xid8 = 18446744073709551615 | exact |  |
| eq:ty_integer.c_cid | c_cid = 4294967295 | exact |  |
| eq:ty_number.c_float4 | c_float4 = NaN | not expressible | a Float holds no NaN |
| eq:ty_number.c_float8 | c_float8 = NaN | exact |  |
| eq:ty_number.c_numeric | c_numeric = NaN | exact |  |
| eq:ty_number.c_numeric_20_5 | c_numeric_20_5 = 12345678901234.56789 | exact |  |
| eq:ty_number.c_money | c_money = $1,234.56 | exact |  |
| eq:ty_text.c_text | c_text =  | exact |  |
| eq:ty_text.c_varchar | c_varchar = abc | exact |  |
| eq:ty_text.c_varchar_10 | c_varchar_10 = exactly10! | exact |  |
| eq:ty_text.c_bpchar | c_bpchar = ab    | exact |  |
| eq:ty_text.c_char | c_char = a | exact |  |
| eq:ty_text.c_name | c_name = pg_class | exact |  |
| eq:ty_binary.c_bytea | c_bytea = \\xdeadbeef | exact |  |
| eq:ty_binary.c_bit | c_bit = 10101010 | exact |  |
| eq:ty_binary.c_varbit | c_varbit = 101 | exact |  |
| eq:ty_datetime.c_date | c_date = 2024-02-29 | exact |  |
| eq:ty_datetime.c_time | c_time = 00:00:00 | exact |  |
| eq:ty_datetime.c_timetz | c_timetz = 12:34:56.123456+05:30 | exact |  |
| eq:ty_datetime.c_timestamp | c_timestamp = 2020-01-02 03:04:05.123456 | exact |  |
| eq:ty_datetime.c_timestamptz | c_timestamptz = 2020-01-01 22:04:05.123456-05 | exact |  |
| eq:ty_datetime.c_interval | c_interval = 1 year 2 mons 3 days 04:05:06.123456 | exact |  |
| eq:ty_network.c_inet | c_inet = 192.168.1.5/24 | exact |  |
| eq:ty_network.c_cidr | c_cidr = 10.0.0.0/8 | exact |  |
| eq:ty_network.c_macaddr | c_macaddr = 08:00:2b:01:02:03 | exact |  |
| eq:ty_network.c_macaddr8 | c_macaddr8 = 08:00:2b:01:02:03:04:05 | exact |  |
| eq:ty_json.c_json | c_json = {"b":1,"a":2} | not expressible | [{"message": "database query error", "extensions": {"path": "$", "code": "unexpected", "internal": … |
| eq:ty_json.c_jsonb | c_jsonb = {"a": 2, "bb": 1, "ccc": 3} | exact |  |
| eq:ty_json.c_jsonpath | c_jsonpath = $."a"[*]?(@ > 1) | not expressible | [{"message": "database query error", "extensions": {"path": "$", "code": "unexpected", "internal": … |
| eq:ty_uuid_xml.c_uuid | c_uuid = 00000000-0000-0000-0000-000000000000 | exact |  |
| eq:ty_uuid_xml.c_xml | c_xml = <a b="1">x &amp; y</a> | not expressible | [{"message": "database query error", "extensions": {"path": "$", "code": "unexpected", "internal": … |
| eq:ty_geometric.c_point | c_point = (1,2) | not expressible | [{"message": "database query error", "extensions": {"path": "$", "code": "unexpected", "internal": … |
| eq:ty_geometric.c_line | c_line = {1,2,3} | exact |  |
| eq:ty_geometric.c_lseg | c_lseg = [(0,0),(1,1)] | exact |  |
| eq:ty_geometric.c_box | c_box = (1,1),(0,0) | exact |  |
| eq:ty_geometric.c_path | c_path = ((0,0),(1,1),(2,0)) | exact |  |
| eq:ty_geometric.c_polygon | c_polygon = ((0,0),(1,1),(1,0)) | not expressible | [{"message": "database query error", "extensions": {"path": "$", "code": "unexpected", "internal": … |
| eq:ty_geometric.c_circle | c_circle = <(1,1),5> | exact |  |
| eq:ty_textsearch.c_tsvector | c_tsvector = 'a':1 'b':2,3 'c' | exact |  |
| eq:ty_textsearch.c_tsquery | c_tsquery = 'fat' & 'rat' | exact |  |
| eq:ty_range.c_int4range | c_int4range = [1,10) | exact |  |
| eq:ty_range.c_int8range | c_int8range = [9007199254740993,9223372036854775807) | exact |  |
| eq:ty_range.c_numrange | c_numrange = [0.5,1.5] | exact |  |
| eq:ty_range.c_tsrange | c_tsrange = ["2020-01-01 00:00:00.123456",infinity) | exact |  |
| eq:ty_range.c_tstzrange | c_tstzrange = ["2019-12-31 19:00:00-05","2020-05-31 1… | exact |  |
| eq:ty_range.c_daterange | c_daterange = [2024-01-01,infinity) | exact |  |
| eq:ty_multirange.c_int4multirange | c_int4multirange = {[1,3),[5,7)} | exact |  |
| eq:ty_multirange.c_int8multirange | c_int8multirange = {[9007199254740993,9007199254740995)} | exact |  |
| eq:ty_multirange.c_nummultirange | c_nummultirange = {[0.5,1.5],[2,3]} | exact |  |
| eq:ty_multirange.c_tsmultirange | c_tsmultirange = {["2020-01-01 00:00:00.123456","2020-01… | exact |  |
| eq:ty_multirange.c_tstzmultirange | c_tstzmultirange = {["2019-12-31 19:00:00-05","2020-01-01 … | exact |  |
| eq:ty_multirange.c_datemultirange | c_datemultirange = {[2024-01-01,2024-01-05),[2024-02-01,20… | exact |  |
| eq:ty_system.c_aclitem | c_aclitem = provisa=arwdDxt/provisa | exact |  |
| eq:ty_system.c_int2vector | c_int2vector = 1 2 3 | not expressible | [{"message": "database query error", "extensions": {"path": "$", "code": "unexpected", "internal": … |
| eq:ty_system.c_oidvector | c_oidvector = 1 2 3 | not expressible | [{"message": "database query error", "extensions": {"path": "$", "code": "unexpected", "internal": … |
| eq:ty_system.c_tid | c_tid = (0,1) | exact |  |
| eq:ty_system.c_pg_lsn | c_pg_lsn = 16/B374D848 | exact |  |
| eq:ty_system.c_pg_snapshot | c_pg_snapshot = 10:20:10,14,15 | not expressible | [{"message": "database query error", "extensions": {"path": "$", "code": "unexpected", "internal": … |
| eq:ty_system.c_txid_snapshot | c_txid_snapshot = 10:20:10,14,15 | not expressible | [{"message": "database query error", "extensions": {"path": "$", "code": "unexpected", "internal": … |
| eq:ty_system.c_refcursor | c_refcursor = cursor_1 | not expressible | [{"message": "database query error", "extensions": {"path": "$", "code": "unexpected", "internal": … |
| eq:ty_system.c_regclass | c_regclass = pg_class | exact |  |
| eq:ty_system.c_regcollation | c_regcollation = "default" | exact |  |
| eq:ty_system.c_regconfig | c_regconfig = english | exact |  |
| eq:ty_system.c_regdictionary | c_regdictionary = simple | exact |  |
| eq:ty_system.c_regnamespace | c_regnamespace = pg_catalog | exact |  |
| eq:ty_system.c_regoper | c_regoper = \|\|/ | exact |  |
| eq:ty_system.c_regoperator | c_regoperator = +(integer,integer) | exact |  |
| eq:ty_system.c_regproc | c_regproc = now | exact |  |
| eq:ty_system.c_regprocedure | c_regprocedure = now() | exact |  |
| eq:ty_system.c_regrole | c_regrole = provisa | exact |  |
| eq:ty_system.c_regtype | c_regtype = integer | exact |  |
| eq:ty_enum.c_enum | c_enum = sad | exact |  |
| eq:ty_composite.c_pair | c_pair = (1,x) | exact |  |
| eq:ty_composite.c_nest | c_nest = ("(1,x)","{a,""b,c""}","2020-01-01 22:0… | exact |  |
| eq:ty_domain.c_posint | c_posint = 2147483647 | exact |  |
| eq:ty_domain.c_code | c_code = ABC | exact |  |
| eq:ty_domain.c_price | c_price = 12.30 | exact |  |
| eq:ty_domain.c_instant | c_instant = 2020-01-01 22:04:05.123456-05 | exact |  |
| eq:ty_domain.c_doc | c_doc = {"a": null, "b": 1} | exact |  |
| eq:ty_array.c_int4_arr | c_int4_arr = {} | exact |  |
| eq:ty_array.c_int8_arr | c_int8_arr = {9007199254740993,-9223372036854775808} | exact |  |
| eq:ty_array.c_text_arr | c_text_arr = {} | exact |  |
| eq:ty_array.c_timestamptz_arr | c_timestamptz_arr = {} | exact |  |
| eq:ty_array.c_timestamp_arr | c_timestamp_arr = {"2020-01-02 03:04:05.123456",infinity,… | exact |  |
| eq:ty_array.c_date_arr | c_date_arr = {2024-02-29,infinity,"0044-03-15 BC",NU… | exact |  |
| eq:ty_array.c_jsonb_arr | c_jsonb_arr = {} | exact |  |
| eq:ty_array.c_json_arr | c_json_arr = {"{\\"b\\":1,\\"a\\":2}","null",NULL} | not expressible | [{"message": "database query error", "extensions": {"path": "$", "code": "unexpected", "internal": … |
| eq:ty_array.c_numeric_arr | c_numeric_arr = {1.10,NaN,Infinity,12345678901234567890… | exact |  |
| eq:ty_array.c_float8_arr | c_float8_arr = {NaN,Infinity,-Infinity,0.1,NULL} | exact |  |
| eq:ty_array.c_enum_arr | c_enum_arr = {} | exact |  |
| eq:ty_array.c_bool_arr | c_bool_arr = {t,f,NULL} | exact |  |
| eq:ty_array.c_bytea_arr | c_bytea_arr = {"\\\\xdead","\\\\x",NULL} | exact |  |
| eq:ty_array.c_uuid_arr | c_uuid_arr = {a0eebc99-9c0b-4ef8-bb6d-6bb9bd380a11,N… | exact |  |
| eq:ty_array.c_interval_arr | c_interval_arr = {"1 year 2 mons 3 days 04:05:06.123456"… | exact |  |
| eq:ty_array.c_inet_arr | c_inet_arr = {192.168.1.5/24,::1,NULL} | exact |  |
| eq:ty_array.c_pair_arr | c_pair_arr = {"(1,x)","(,\\"a,b\\")",NULL} | exact |  |
| eq:ty_array.c_range_arr | c_range_arr = {"[1,3)",empty,NULL} | exact |  |

##### Each type's own operators: 7 exact, 0 wrong rows, 12 not expressible

| case | filter | grade | detail |
|---|---|---|---|
| jsonb_contains | c_jsonb @> '{"a":1}' | exact |  |
| jsonb_contained_by | c_jsonb <@ '{"a":1,"b":2,"c":3}' | exact |  |
| jsonb_has_key | c_jsonb ? 'a' | exact |  |
| jsonb_has_any_key | c_jsonb ?\| ARRAY['k','b'] | exact |  |
| jsonb_has_all_keys | c_jsonb ?& ARRAY['a','b'] | exact |  |
| jsonb_path_exists | c_jsonb @? '$.a.b[*] ? (@ == 2)' | not expressible | no such operator; the filter offers: _cast, _contained_in, _contains, _eq, _gt, _gte, _has_key, _ha… |
| array_contains | c_int4_arr @> ARRAY[1] | not expressible | no such operator; the filter offers: _contained_in, _contains, _eq, _gt, _gte, _in, _is_null, _lt, … |
| array_overlaps | c_int4_arr && ARRAY[3,9] | not expressible | no such operator; the filter offers: _contained_in, _contains, _eq, _gt, _gte, _in, _is_null, _lt, … |
| array_contained_by | c_int4_arr <@ ARRAY[1,2,3,4] | not expressible | no such operator; the filter offers: _contained_in, _contains, _eq, _gt, _gte, _in, _is_null, _lt, … |
| array_element_equals | 'b' = ANY(c_text_arr) | not expressible | no such operator; the filter offers: _contained_in, _contains, _eq, _gt, _gte, _in, _is_null, _lt, … |
| range_overlaps | c_int4range && '[8,12)' | not expressible | no such operator; the filter offers: _eq, _gt, _gte, _in, _is_null, _lt, _lte, _neq, _nin |
| range_contains_element | c_int4range @> 9 | not expressible | no such operator; the filter offers: _eq, _gt, _gte, _in, _is_null, _lt, _lte, _neq, _nin |
| range_adjacent | c_int4range -\|- '[10,12)' | not expressible | no such operator; the filter offers: _eq, _gt, _gte, _in, _is_null, _lt, _lte, _neq, _nin |
| fulltext_match | c_tsvector @@ 'fat & rat' | not expressible | no such operator; the filter offers: _eq, _gt, _gte, _in, _is_null, _lt, _lte, _neq, _nin |
| inet_contained_in_net | c_inet <<= '10.0.0.0/8' | not expressible | no such operator; the filter offers: _eq, _gt, _gte, _in, _is_null, _lt, _lte, _neq, _nin |
| cidr_contains_host | c_cidr >>= '192.168.100.200' | not expressible | no such operator; the filter offers: _eq, _gt, _gte, _in, _is_null, _lt, _lte, _neq, _nin |
| interval_greater_than | c_interval > '1 day' | exact |  |
| timestamptz_after | c_timestamptz > '2024-01-01 00:00:00+00' | exact |  |
| timestamptz_plus_interval_after | c_timestamptz + interval '1 day' > '2024-11-03 06:00:00+00' | not expressible | no such operator; the filter offers: _eq, _gt, _gte, _in, _is_null, _lt, _lte, _neq, _nin |

### PostGraphile v5

PostgreSQL 16.16 (Debian 16.16-1.pgdg13+1), session time zone America/New_York. Graded against PostgreSQL's text of each value.

#### Values by family

| table | exact | changed | refused | total |
|---|---:|---:|---:|---:|
| ty_integer | 15 | 0 | 9 | 24 |
| ty_number | 13 | 4 | 19 | 36 |
| ty_text | 22 | 0 | 0 | 22 |
| ty_binary | 0 | 0 | 13 | 13 |
| ty_datetime | 6 | 27 | 21 | 54 |
| ty_network | 16 | 1 | 0 | 17 |
| ty_json | 17 | 9 | 0 | 26 |
| ty_uuid_xml | 8 | 1 | 0 | 9 |
| ty_geometric | 0 | 0 | 18 | 18 |
| ty_textsearch | 0 | 0 | 12 | 12 |
| ty_range | 0 | 0 | 24 | 24 |
| ty_multirange | 0 | 0 | 14 | 14 |
| ty_system | 20 | 0 | 31 | 51 |
| ty_enum | 0 | 0 | 6 | 6 |
| ty_composite | 0 | 0 | 6 | 6 |
| ty_domain | 11 | 2 | 0 | 13 |
| ty_array | 0 | 0 | 52 | 52 |
| ty_array_each | 127 | 8 | 117 | 252 |
| **all** | **255** | **52** | **342** | **649** |

#### Every value

| table | column | type | case | PostgreSQL text | grade | returned or error |
|---|---|---|---|---|---|---|
| ty_integer | c_bool | bool | true | t | exact |  |
| ty_integer | c_bool | bool | false | f | exact |  |
| ty_integer | c_bool | bool | null | NULL | exact |  |
| ty_integer | c_int2 | int2 | max | 32767 | exact |  |
| ty_integer | c_int2 | int2 | min | -32768 | exact |  |
| ty_integer | c_int2 | int2 | zero | 0 | exact |  |
| ty_integer | c_int2 | int2 | null | NULL | exact |  |
| ty_integer | c_int4 | int4 | max | 2147483647 | exact |  |
| ty_integer | c_int4 | int4 | min | -2147483648 | exact |  |
| ty_integer | c_int4 | int4 | null | NULL | exact |  |
| ty_integer | c_int8 | int8 | above_2_53 | 9007199254740993 | exact |  |
| ty_integer | c_int8 | int8 | 2_53 | 9007199254740992 | exact |  |
| ty_integer | c_int8 | int8 | max | 9223372036854775807 | exact |  |
| ty_integer | c_int8 | int8 | min | -9223372036854775808 | exact |  |
| ty_integer | c_int8 | int8 | null | NULL | exact |  |
| ty_integer | c_oid | oid | max | 4294967295 | refused | [{"message": "An error occurred (logged with hash: 'BdTeNKkyQ6bApiYMrGvzRzuJ4h0', id: '9KT4D83B8G')… |
| ty_integer | c_oid | oid | zero | 0 | refused | [{"message": "An error occurred (logged with hash: 'BdTeNKkyQ6bApiYMrGvzRzuJ4h0', id: '9KT4D83B8G')… |
| ty_integer | c_oid | oid | null | NULL | refused | [{"message": "An error occurred (logged with hash: 'BdTeNKkyQ6bApiYMrGvzRzuJ4h0', id: '9KT4D83B8G')… |
| ty_integer | c_xid | xid | max | 4294967295 | refused | no field for column c_xid |
| ty_integer | c_xid | xid | null | NULL | refused | no field for column c_xid |
| ty_integer | c_xid8 | xid8 | max | 18446744073709551615 | refused | no field for column c_xid8 |
| ty_integer | c_xid8 | xid8 | null | NULL | refused | no field for column c_xid8 |
| ty_integer | c_cid | cid | max | 4294967295 | refused | no field for column c_cid |
| ty_integer | c_cid | cid | null | NULL | refused | no field for column c_cid |
| ty_number | c_float4 | float4 | nan | NaN | refused | [{"message": "Float cannot represent non numeric value: NaN", "locations": [{"line": "1", "column":… |
| ty_number | c_float4 | float4 | infinity | Infinity | refused | [{"message": "Float cannot represent non numeric value: NaN", "locations": [{"line": "1", "column":… |
| ty_number | c_float4 | float4 | neg_infinity | -Infinity | refused | [{"message": "Float cannot represent non numeric value: NaN", "locations": [{"line": "1", "column":… |
| ty_number | c_float4 | float4 | tenth | 0.1 | refused | [{"message": "Float cannot represent non numeric value: NaN", "locations": [{"line": "1", "column":… |
| ty_number | c_float4 | float4 | above_2_24 | 1.6777216e+07 | refused | [{"message": "Float cannot represent non numeric value: NaN", "locations": [{"line": "1", "column":… |
| ty_number | c_float4 | float4 | max | 3.4028235e+38 | refused | [{"message": "Float cannot represent non numeric value: NaN", "locations": [{"line": "1", "column":… |
| ty_number | c_float4 | float4 | denormal | 1e-45 | refused | [{"message": "Float cannot represent non numeric value: NaN", "locations": [{"line": "1", "column":… |
| ty_number | c_float4 | float4 | neg_zero | -0 | refused | [{"message": "Float cannot represent non numeric value: NaN", "locations": [{"line": "1", "column":… |
| ty_number | c_float4 | float4 | null | NULL | refused | [{"message": "Float cannot represent non numeric value: NaN", "locations": [{"line": "1", "column":… |
| ty_number | c_float8 | float8 | nan | NaN | refused | [{"message": "Float cannot represent non numeric value: NaN", "locations": [{"line": "1", "column":… |
| ty_number | c_float8 | float8 | infinity | Infinity | refused | [{"message": "Float cannot represent non numeric value: NaN", "locations": [{"line": "1", "column":… |
| ty_number | c_float8 | float8 | neg_infinity | -Infinity | refused | [{"message": "Float cannot represent non numeric value: NaN", "locations": [{"line": "1", "column":… |
| ty_number | c_float8 | float8 | tenth | 0.1 | refused | [{"message": "Float cannot represent non numeric value: NaN", "locations": [{"line": "1", "column":… |
| ty_number | c_float8 | float8 | sum_noise | 0.30000000000000004 | refused | [{"message": "Float cannot represent non numeric value: NaN", "locations": [{"line": "1", "column":… |
| ty_number | c_float8 | float8 | max | 1.7976931348623157e+308 | refused | [{"message": "Float cannot represent non numeric value: NaN", "locations": [{"line": "1", "column":… |
| ty_number | c_float8 | float8 | denormal | 5e-324 | refused | [{"message": "Float cannot represent non numeric value: NaN", "locations": [{"line": "1", "column":… |
| ty_number | c_float8 | float8 | neg_zero | -0 | refused | [{"message": "Float cannot represent non numeric value: NaN", "locations": [{"line": "1", "column":… |
| ty_number | c_float8 | float8 | above_2_53 | 9.007199254740992e+15 | refused | [{"message": "Float cannot represent non numeric value: NaN", "locations": [{"line": "1", "column":… |
| ty_number | c_float8 | float8 | null | NULL | refused | [{"message": "Float cannot represent non numeric value: NaN", "locations": [{"line": "1", "column":… |
| ty_number | c_numeric | numeric | nan | NaN | exact |  |
| ty_number | c_numeric | numeric | infinity | Infinity | exact |  |
| ty_number | c_numeric | numeric | neg_infinity | -Infinity | exact |  |
| ty_number | c_numeric | numeric | full_precision | 123456789012345678901234567890.123456789012345678901234567890 | exact |  |
| ty_number | c_numeric | numeric | tiny | 0.000000000000000000000000000001 | exact |  |
| ty_number | c_numeric | numeric | trailing_zero | 0.10 | exact |  |
| ty_number | c_numeric | numeric | neg_zero | 0.0 | exact |  |
| ty_number | c_numeric | numeric | huge | 99999999999999999999999999999999999999.9999 | exact |  |
| ty_number | c_numeric | numeric | null | NULL | exact |  |
| ty_number | c_numeric_20_5 | numeric | scaled | 12345678901234.56789 | exact |  |
| ty_number | c_numeric_20_5 | numeric | neg_small | -0.00001 | exact |  |
| ty_number | c_numeric_20_5 | numeric | null | NULL | exact |  |
| ty_number | c_money | money | amount | $1,234.56 | changed | 1234.56 |
| ty_number | c_money | money | negative | -$0.01 | changed | -0.01 |
| ty_number | c_money | money | max | $92,233,720,368,547,758.07 | changed | 92233720368547760 |
| ty_number | c_money | money | zero | $0.00 | changed | 0 |
| ty_number | c_money | money | null | NULL | exact |  |
| ty_text | c_text | text | empty |  | exact |  |
| ty_text | c_text | text | padded |  lead and trail  | exact |  |
| ty_text | c_text | text | unicode | héllo ✓ 🙂 | exact |  |
| ty_text | c_text | text | control | line1⏎line2⇥tab | exact |  |
| ty_text | c_text | text | quote_backslash | "quoted" \\ back | exact |  |
| ty_text | c_text | text | null_word | NULL | exact |  |
| ty_text | c_text | text | long | abababababababababababababababababababababababababababababababababababababababababababababababababa… | exact |  |
| ty_text | c_text | text | null | NULL | exact |  |
| ty_text | c_varchar | varchar | plain | abc | exact |  |
| ty_text | c_varchar | varchar | empty |  | exact |  |
| ty_text | c_varchar | varchar | null | NULL | exact |  |
| ty_text | c_varchar_10 | varchar | full | exactly10! | exact |  |
| ty_text | c_varchar_10 | varchar | null | NULL | exact |  |
| ty_text | c_bpchar | bpchar | padded | ab    | exact |  |
| ty_text | c_bpchar | bpchar | full | abcde | exact |  |
| ty_text | c_bpchar | bpchar | null | NULL | exact |  |
| ty_text | c_char | char | letter | a | exact |  |
| ty_text | c_char | char | empty |  | exact |  |
| ty_text | c_char | char | null | NULL | exact |  |
| ty_text | c_name | name | catalog | pg_class | exact |  |
| ty_text | c_name | name | spaces | a name with spaces | exact |  |
| ty_text | c_name | name | null | NULL | exact |  |
| ty_binary | c_bytea | bytea | deadbeef | \\xdeadbeef | refused | no query field for table ty_binary |
| ty_binary | c_bytea | bytea | empty | \\x | refused | no query field for table ty_binary |
| ty_binary | c_bytea | bytea | nul_byte | \\x00 | refused | no query field for table ty_binary |
| ty_binary | c_bytea | bytea | high_and_nul | \\x00ff00 | refused | no query field for table ty_binary |
| ty_binary | c_bytea | bytea | long | \\xabababababababababababababababababababababababababababababababababababababababababababababababab… | refused | no query field for table ty_binary |
| ty_binary | c_bytea | bytea | null | NULL | refused | no query field for table ty_binary |
| ty_binary | c_bit | bit | pattern | 10101010 | refused | no query field for table ty_binary |
| ty_binary | c_bit | bit | zero | 00000000 | refused | no query field for table ty_binary |
| ty_binary | c_bit | bit | null | NULL | refused | no query field for table ty_binary |
| ty_binary | c_varbit | varbit | short | 101 | refused | no query field for table ty_binary |
| ty_binary | c_varbit | varbit | empty |  | refused | no query field for table ty_binary |
| ty_binary | c_varbit | varbit | one | 1 | refused | no query field for table ty_binary |
| ty_binary | c_varbit | varbit | null | NULL | refused | no query field for table ty_binary |
| ty_datetime | c_date | date | leap_day | 2024-02-29 | refused | [{"message": "An error occurred (logged with hash: 'DMr7f0QGo-JGg2_3cKZjHWgekRo', id: 'AGU49M8YWQ')… |
| ty_datetime | c_date | date | infinity | infinity | refused | [{"message": "An error occurred (logged with hash: 'DMr7f0QGo-JGg2_3cKZjHWgekRo', id: 'AGU49M8YWQ')… |
| ty_datetime | c_date | date | neg_infinity | -infinity | refused | [{"message": "An error occurred (logged with hash: 'DMr7f0QGo-JGg2_3cKZjHWgekRo', id: 'AGU49M8YWQ')… |
| ty_datetime | c_date | date | year_1 | 0001-01-01 | refused | [{"message": "An error occurred (logged with hash: 'DMr7f0QGo-JGg2_3cKZjHWgekRo', id: 'AGU49M8YWQ')… |
| ty_datetime | c_date | date | bc | 0044-03-15 BC | refused | [{"message": "An error occurred (logged with hash: 'DMr7f0QGo-JGg2_3cKZjHWgekRo', id: 'AGU49M8YWQ')… |
| ty_datetime | c_date | date | min | 4713-01-01 BC | refused | [{"message": "An error occurred (logged with hash: 'DMr7f0QGo-JGg2_3cKZjHWgekRo', id: 'AGU49M8YWQ')… |
| ty_datetime | c_date | date | year_10000 | 10000-01-01 | refused | [{"message": "An error occurred (logged with hash: 'DMr7f0QGo-JGg2_3cKZjHWgekRo', id: 'AGU49M8YWQ')… |
| ty_datetime | c_date | date | max | 5874897-12-31 | refused | [{"message": "An error occurred (logged with hash: 'DMr7f0QGo-JGg2_3cKZjHWgekRo', id: 'AGU49M8YWQ')… |
| ty_datetime | c_date | date | null | NULL | refused | [{"message": "An error occurred (logged with hash: 'DMr7f0QGo-JGg2_3cKZjHWgekRo', id: 'AGU49M8YWQ')… |
| ty_datetime | c_time | time | midnight | 00:00:00 | changed | "00:00:00.000000" |
| ty_datetime | c_time | time | microseconds | 12:34:56.123456 | exact |  |
| ty_datetime | c_time | time | last_microsecond | 23:59:59.999999 | exact |  |
| ty_datetime | c_time | time | end_of_day | 24:00:00 | changed | "00:00:00.000000" |
| ty_datetime | c_time | time | null | NULL | exact |  |
| ty_datetime | c_timetz | timetz | offset_530 | 12:34:56.123456+05:30 | changed | "02:04:56.123456-05:00" |
| ty_datetime | c_timetz | timetz | max_offset | 23:59:59.999999-15:59 | changed | "10:58:59.999999-05:00" |
| ty_datetime | c_timetz | timetz | utc | 00:00:00+00 | changed | "19:00:00.000000-05:00" |
| ty_datetime | c_timetz | timetz | null | NULL | exact |  |
| ty_datetime | c_timestamp | timestamp | microseconds | 2020-01-02 03:04:05.123456 | changed | "2020-01-02T03:04:05.123456" |
| ty_datetime | c_timestamp | timestamp | infinity | infinity | changed | null |
| ty_datetime | c_timestamp | timestamp | neg_infinity | -infinity | changed | null |
| ty_datetime | c_timestamp | timestamp | bc | 0044-03-15 12:00:00 BC | changed | "0044-03-15T12:00:00.000000" |
| ty_datetime | c_timestamp | timestamp | min | 4713-01-01 00:00:00 BC | changed | "4713-01-01T00:00:00.000000" |
| ty_datetime | c_timestamp | timestamp | year_10000 | 10000-01-01 00:00:00 | changed | "10000-01-01T00:00:00.000000" |
| ty_datetime | c_timestamp | timestamp | max | 294276-12-31 23:59:59.999999 | changed | "294276-12-31T23:59:59.999999" |
| ty_datetime | c_timestamp | timestamp | dst_gap | 2024-03-10 02:30:00 | changed | "2024-03-10T02:30:00.000000" |
| ty_datetime | c_timestamp | timestamp | dst_ambiguous | 2024-11-03 01:30:00 | changed | "2024-11-03T01:30:00.000000" |
| ty_datetime | c_timestamp | timestamp | leap_day | 2024-02-29 23:59:59.999999 | changed | "2024-02-29T23:59:59.999999" |
| ty_datetime | c_timestamp | timestamp | null | NULL | exact |  |
| ty_datetime | c_timestamptz | timestamptz | microseconds | 2020-01-01 22:04:05.123456-05 | changed | "2020-01-01T22:04:05.123456-05:00" |
| ty_datetime | c_timestamptz | timestamptz | epoch | 1969-12-31 19:00:00-05 | changed | "1969-12-31T19:00:00.000000-05:00" |
| ty_datetime | c_timestamptz | timestamptz | infinity | infinity | changed | null |
| ty_datetime | c_timestamptz | timestamptz | neg_infinity | -infinity | changed | null |
| ty_datetime | c_timestamptz | timestamptz | bc | 0044-03-15 07:03:58-04:56:02 BC | changed | "0044-03-15T07:03:58.000000-04:56" |
| ty_datetime | c_timestamptz | timestamptz | year_10000 | 10000-01-01 07:00:00-05 | changed | "10000-01-01T07:00:00.000000-05:00" |
| ty_datetime | c_timestamptz | timestamptz | max | 294276-12-31 18:59:59.999999-05 | changed | "294276-12-31T18:59:59.999999-05:00" |
| ty_datetime | c_timestamptz | timestamptz | dst_spring_before | 2024-03-10 01:59:59.999999-05 | changed | "2024-03-10T01:59:59.999999-05:00" |
| ty_datetime | c_timestamptz | timestamptz | dst_spring_after | 2024-03-10 03:00:00-04 | changed | "2024-03-10T03:00:00.000000-04:00" |
| ty_datetime | c_timestamptz | timestamptz | dst_fall_first_1_30 | 2024-11-03 01:30:00-04 | changed | "2024-11-03T01:30:00.000000-04:00" |
| ty_datetime | c_timestamptz | timestamptz | dst_fall_second_1_30 | 2024-11-03 01:30:00-05 | changed | "2024-11-03T01:30:00.000000-05:00" |
| ty_datetime | c_timestamptz | timestamptz | offset_530_input | 2020-06-15 02:30:00-04 | changed | "2020-06-15T02:30:00.000000-04:00" |
| ty_datetime | c_timestamptz | timestamptz | null | NULL | exact |  |
| ty_datetime | c_interval | interval | composite | 1 year 2 mons 3 days 04:05:06.123456 | refused | [{"message": "Field \\"cInterval\\" of type \\"Interval\\" must have a selection of subfields. Did … |
| ty_datetime | c_interval | interval | negative | -1 days -02:00:00 | refused | [{"message": "Field \\"cInterval\\" of type \\"Interval\\" must have a selection of subfields. Did … |
| ty_datetime | c_interval | interval | mixed_sign | 1 mon -1 days | refused | [{"message": "Field \\"cInterval\\" of type \\"Interval\\" must have a selection of subfields. Did … |
| ty_datetime | c_interval | interval | zero | 00:00:00 | refused | [{"message": "Field \\"cInterval\\" of type \\"Interval\\" must have a selection of subfields. Did … |
| ty_datetime | c_interval | interval | microsecond | 00:00:00.000001 | refused | [{"message": "Field \\"cInterval\\" of type \\"Interval\\" must have a selection of subfields. Did … |
| ty_datetime | c_interval | interval | years | 178000000 years | refused | [{"message": "Field \\"cInterval\\" of type \\"Interval\\" must have a selection of subfields. Did … |
| ty_datetime | c_interval | interval | days | 2147483647 days | refused | [{"message": "Field \\"cInterval\\" of type \\"Interval\\" must have a selection of subfields. Did … |
| ty_datetime | c_interval | interval | iso8601 | 1 year 2 mons 3 days 04:05:06.5 | refused | [{"message": "Field \\"cInterval\\" of type \\"Interval\\" must have a selection of subfields. Did … |
| ty_datetime | c_interval | interval | one_day | 1 day | refused | [{"message": "Field \\"cInterval\\" of type \\"Interval\\" must have a selection of subfields. Did … |
| ty_datetime | c_interval | interval | one_hour | 01:00:00 | refused | [{"message": "Field \\"cInterval\\" of type \\"Interval\\" must have a selection of subfields. Did … |
| ty_datetime | c_interval | interval | two_days | 2 days | refused | [{"message": "Field \\"cInterval\\" of type \\"Interval\\" must have a selection of subfields. Did … |
| ty_datetime | c_interval | interval | null | NULL | refused | [{"message": "Field \\"cInterval\\" of type \\"Interval\\" must have a selection of subfields. Did … |
| ty_network | c_inet | inet | host_in_24 | 192.168.1.5/24 | exact |  |
| ty_network | c_inet | inet | loopback_v6 | ::1 | exact |  |
| ty_network | c_inet | inet | v6_net | 2001:db8::/32 | changed | "2001:db8::" |
| ty_network | c_inet | inet | ten | 10.1.2.3 | exact |  |
| ty_network | c_inet | inet | mapped | ::ffff:1.2.3.4 | exact |  |
| ty_network | c_inet | inet | null | NULL | exact |  |
| ty_network | c_cidr | cidr | ten_8 | 10.0.0.0/8 | exact |  |
| ty_network | c_cidr | cidr | net_25 | 192.168.100.128/25 | exact |  |
| ty_network | c_cidr | cidr | v6_32 | 2001:db8::/32 | exact |  |
| ty_network | c_cidr | cidr | default_v6 | ::/0 | exact |  |
| ty_network | c_cidr | cidr | null | NULL | exact |  |
| ty_network | c_macaddr | macaddr | colons | 08:00:2b:01:02:03 | exact |  |
| ty_network | c_macaddr | macaddr | dashes | ff:ff:ff:ff:ff:ff | exact |  |
| ty_network | c_macaddr | macaddr | null | NULL | exact |  |
| ty_network | c_macaddr8 | macaddr8 | eight | 08:00:2b:01:02:03:04:05 | exact |  |
| ty_network | c_macaddr8 | macaddr8 | six_expanded | 08:00:2b:ff:fe:01:02:03 | exact |  |
| ty_network | c_macaddr8 | macaddr8 | null | NULL | exact |  |
| ty_json | c_json | json | key_order | {"b":1,"a":2} | changed | {"b": 1, "a": 2} |
| ty_json | c_json | json | duplicate_keys | {"a":1,"a":2} | changed | {"a": 2} |
| ty_json | c_json | json | nested_nulls | {"a":null,"b":{"c":null,"d":[null]}} | changed | {"a": null, "b": {"c": null, "d": [null]}} |
| ty_json | c_json | json | empty_array | [] | exact |  |
| ty_json | c_json | json | json_null | null | changed | null |
| ty_json | c_json | json | big_number | 12345678901234567890.12345678901234567890 | changed | 12345678901234567000 |
| ty_json | c_json | json | string | "string" | exact |  |
| ty_json | c_json | json | spaced |  { "spaced" : 1 }  | changed | {"spaced": 1} |
| ty_json | c_json | json | unicode | {"u":"é \\u00e9 \\ud83d\\ude42"} | changed | {"u": "é é 🙂"} |
| ty_json | c_json | json | null | NULL | exact |  |
| ty_json | c_jsonb | jsonb | key_order | {"a": 2, "bb": 1, "ccc": 3} | exact |  |
| ty_json | c_jsonb | jsonb | duplicate_keys | {"a": 2} | exact |  |
| ty_json | c_jsonb | jsonb | nested_nulls | {"a": null, "b": {"c": null, "d": [null]}} | exact |  |
| ty_json | c_jsonb | jsonb | empty_array | [] | exact |  |
| ty_json | c_jsonb | jsonb | json_null | null | changed | null |
| ty_json | c_jsonb | jsonb | big_number | 12345678901234567890.12345678901234567890 | changed | 12345678901234567000 |
| ty_json | c_jsonb | jsonb | true | true | exact |  |
| ty_json | c_jsonb | jsonb | deep | {"a": {"b": [1, 2, {"c": 3}]}} | exact |  |
| ty_json | c_jsonb | jsonb | pair | {"a": 1, "b": 2} | exact |  |
| ty_json | c_jsonb | jsonb | tag | {"k": "v"} | exact |  |
| ty_json | c_jsonb | jsonb | array_tags | ["x", "y"] | exact |  |
| ty_json | c_jsonb | jsonb | unicode | {"u": "é é 🙂"} | exact |  |
| ty_json | c_jsonb | jsonb | null | NULL | exact |  |
| ty_json | c_jsonpath | jsonpath | filter | $."a"[*]?(@ > 1) | exact |  |
| ty_json | c_jsonpath | jsonpath | root | $ | exact |  |
| ty_json | c_jsonpath | jsonpath | null | NULL | exact |  |
| ty_uuid_xml | c_uuid | uuid | zero | 00000000-0000-0000-0000-000000000000 | exact |  |
| ty_uuid_xml | c_uuid | uuid | v4 | a0eebc99-9c0b-4ef8-bb6d-6bb9bd380a11 | exact |  |
| ty_uuid_xml | c_uuid | uuid | upper | a0eebc99-9c0b-4ef8-bb6d-6bb9bd380a11 | exact |  |
| ty_uuid_xml | c_uuid | uuid | braced_bare | a0eebc99-9c0b-4ef8-bb6d-6bb9bd380a11 | exact |  |
| ty_uuid_xml | c_uuid | uuid | null | NULL | exact |  |
| ty_uuid_xml | c_xml | xml | element | <a b="1">x &amp; y</a> | exact |  |
| ty_uuid_xml | c_xml | xml | document | <r><c/></r> | changed | "<?xml version=\\"1.0\\" encoding=\\"UTF-8\\"?><r><c/></r>" |
| ty_uuid_xml | c_xml | xml | comment | <!-- c --> | exact |  |
| ty_uuid_xml | c_xml | xml | null | NULL | exact |  |
| ty_geometric | c_point | point | integers | (1,2) | refused | [{"message": "Field \\"cPoint\\" of type \\"Point\\" must have a selection of subfields. Did you me… |
| ty_geometric | c_point | point | floats | (1.5,-25000000000) | refused | [{"message": "Field \\"cPoint\\" of type \\"Point\\" must have a selection of subfields. Did you me… |
| ty_geometric | c_point | point | tenth | (0.1,0.2) | refused | [{"message": "Field \\"cPoint\\" of type \\"Point\\" must have a selection of subfields. Did you me… |
| ty_geometric | c_point | point | null | NULL | refused | [{"message": "Field \\"cPoint\\" of type \\"Point\\" must have a selection of subfields. Did you me… |
| ty_geometric | c_line | line | abc | {1,2,3} | refused | [{"message": "Field \\"cLine\\" of type \\"Line\\" must have a selection of subfields. Did you mean… |
| ty_geometric | c_line | line | horizontal | {0,-1,5} | refused | [{"message": "Field \\"cLine\\" of type \\"Line\\" must have a selection of subfields. Did you mean… |
| ty_geometric | c_line | line | null | NULL | refused | [{"message": "Field \\"cLine\\" of type \\"Line\\" must have a selection of subfields. Did you mean… |
| ty_geometric | c_lseg | lseg | diagonal | [(0,0),(1,1)] | refused | [{"message": "Field \\"cLseg\\" of type \\"LineSegment\\" must have a selection of subfields. Did y… |
| ty_geometric | c_lseg | lseg | null | NULL | refused | [{"message": "Field \\"cLseg\\" of type \\"LineSegment\\" must have a selection of subfields. Did y… |
| ty_geometric | c_box | box | unit | (1,1),(0,0) | refused | [{"message": "Field \\"cBox\\" of type \\"Box\\" must have a selection of subfields. Did you mean \… |
| ty_geometric | c_box | box | null | NULL | refused | [{"message": "Field \\"cBox\\" of type \\"Box\\" must have a selection of subfields. Did you mean \… |
| ty_geometric | c_path | path | closed | ((0,0),(1,1),(2,0)) | refused | [{"message": "Field \\"cPath\\" of type \\"Path\\" must have a selection of subfields. Did you mean… |
| ty_geometric | c_path | path | open | [(0,0),(1,1)] | refused | [{"message": "Field \\"cPath\\" of type \\"Path\\" must have a selection of subfields. Did you mean… |
| ty_geometric | c_path | path | null | NULL | refused | [{"message": "Field \\"cPath\\" of type \\"Path\\" must have a selection of subfields. Did you mean… |
| ty_geometric | c_polygon | polygon | triangle | ((0,0),(1,1),(1,0)) | refused | [{"message": "Field \\"cPolygon\\" of type \\"Polygon\\" must have a selection of subfields. Did yo… |
| ty_geometric | c_polygon | polygon | null | NULL | refused | [{"message": "Field \\"cPolygon\\" of type \\"Polygon\\" must have a selection of subfields. Did yo… |
| ty_geometric | c_circle | circle | five | <(1,1),5> | refused | [{"message": "Field \\"cCircle\\" of type \\"Circle\\" must have a selection of subfields. Did you … |
| ty_geometric | c_circle | circle | null | NULL | refused | [{"message": "Field \\"cCircle\\" of type \\"Circle\\" must have a selection of subfields. Did you … |
| ty_textsearch | c_tsvector | tsvector | positions | 'a':1 'b':2,3 'c' | refused | no field for column c_tsvector |
| ty_textsearch | c_tsvector | tsvector | lexemes | 'cat':3 'fat':2 'mat':7 'quoted word':1 'sat':4 | refused | no field for column c_tsvector |
| ty_textsearch | c_tsvector | tsvector | english | 'brown':3 'fox':4 'jump':5 'quick':2 | refused | no field for column c_tsvector |
| ty_textsearch | c_tsvector | tsvector | empty |  | refused | no field for column c_tsvector |
| ty_textsearch | c_tsvector | tsvector | rat | 'fat':1 'rat':2 | refused | no field for column c_tsvector |
| ty_textsearch | c_tsvector | tsvector | null | NULL | refused | no field for column c_tsvector |
| ty_textsearch | c_tsquery | tsquery | and | 'fat' & 'rat' | refused | no field for column c_tsquery |
| ty_textsearch | c_tsquery | tsquery | phrase | 'a' <-> 'b' | refused | no field for column c_tsquery |
| ty_textsearch | c_tsquery | tsquery | not_or | !'x' \| 'y' & 'z' | refused | no field for column c_tsquery |
| ty_textsearch | c_tsquery | tsquery | prefix | 'a':* | refused | no field for column c_tsquery |
| ty_textsearch | c_tsquery | tsquery | null | NULL | refused | no field for column c_tsquery |
| ty_textsearch | c_gtsvector | gtsvector | null | NULL | refused | no field for column c_gtsvector |
| ty_range | c_int4range | int4range | half_open | [1,10) | refused | [{"message": "Field \\"cInt4Range\\" of type \\"IntRange\\" must have a selection of subfields. Did… |
| ty_range | c_int4range | int4range | overlapping | [5,15) | refused | [{"message": "Field \\"cInt4Range\\" of type \\"IntRange\\" must have a selection of subfields. Did… |
| ty_range | c_int4range | int4range | far | [20,30) | refused | [{"message": "Field \\"cInt4Range\\" of type \\"IntRange\\" must have a selection of subfields. Did… |
| ty_range | c_int4range | int4range | empty | empty | refused | [{"message": "Field \\"cInt4Range\\" of type \\"IntRange\\" must have a selection of subfields. Did… |
| ty_range | c_int4range | int4range | unbounded | (,) | refused | [{"message": "Field \\"cInt4Range\\" of type \\"IntRange\\" must have a selection of subfields. Did… |
| ty_range | c_int4range | int4range | open_end | [1,) | refused | [{"message": "Field \\"cInt4Range\\" of type \\"IntRange\\" must have a selection of subfields. Did… |
| ty_range | c_int4range | int4range | point | [3,4) | refused | [{"message": "Field \\"cInt4Range\\" of type \\"IntRange\\" must have a selection of subfields. Did… |
| ty_range | c_int4range | int4range | adjacent | [10,12) | refused | [{"message": "Field \\"cInt4Range\\" of type \\"IntRange\\" must have a selection of subfields. Did… |
| ty_range | c_int4range | int4range | null | NULL | refused | [{"message": "Field \\"cInt4Range\\" of type \\"IntRange\\" must have a selection of subfields. Did… |
| ty_range | c_int8range | int8range | above_2_53 | [9007199254740993,9223372036854775807) | refused | [{"message": "Field \\"cInt8Range\\" of type \\"BigIntRange\\" must have a selection of subfields. … |
| ty_range | c_int8range | int8range | null | NULL | refused | [{"message": "Field \\"cInt8Range\\" of type \\"BigIntRange\\" must have a selection of subfields. … |
| ty_range | c_numrange | numrange | closed | [0.5,1.5] | refused | [{"message": "Field \\"cNumrange\\" of type \\"BigFloatRange\\" must have a selection of subfields.… |
| ty_range | c_numrange | numrange | open_start | (0,) | refused | [{"message": "Field \\"cNumrange\\" of type \\"BigFloatRange\\" must have a selection of subfields.… |
| ty_range | c_numrange | numrange | precise | [1.000000000000000000001,2) | refused | [{"message": "Field \\"cNumrange\\" of type \\"BigFloatRange\\" must have a selection of subfields.… |
| ty_range | c_numrange | numrange | null | NULL | refused | [{"message": "Field \\"cNumrange\\" of type \\"BigFloatRange\\" must have a selection of subfields.… |
| ty_range | c_tsrange | tsrange | to_infinity | ["2020-01-01 00:00:00.123456",infinity) | refused | [{"message": "Field \\"cTsrange\\" of type \\"DatetimeRange\\" must have a selection of subfields. … |
| ty_range | c_tsrange | tsrange | open_start | (,"2020-01-01 00:00:00") | refused | [{"message": "Field \\"cTsrange\\" of type \\"DatetimeRange\\" must have a selection of subfields. … |
| ty_range | c_tsrange | tsrange | null | NULL | refused | [{"message": "Field \\"cTsrange\\" of type \\"DatetimeRange\\" must have a selection of subfields. … |
| ty_range | c_tstzrange | tstzrange | offsets | ["2019-12-31 19:00:00-05","2020-05-31 14:30:00-04") | refused | [{"message": "Field \\"cTstzrange\\" of type \\"DatetimeRange\\" must have a selection of subfields… |
| ty_range | c_tstzrange | tstzrange | null | NULL | refused | [{"message": "Field \\"cTstzrange\\" of type \\"DatetimeRange\\" must have a selection of subfields… |
| ty_range | c_daterange | daterange | to_infinity | [2024-01-01,infinity) | refused | [{"message": "Field \\"cDaterange\\" of type \\"DateRange\\" must have a selection of subfields. Di… |
| ty_range | c_daterange | daterange | open_start | (,2024-01-01) | refused | [{"message": "Field \\"cDaterange\\" of type \\"DateRange\\" must have a selection of subfields. Di… |
| ty_range | c_daterange | daterange | one_day | [2024-01-01,2024-01-02) | refused | [{"message": "Field \\"cDaterange\\" of type \\"DateRange\\" must have a selection of subfields. Di… |
| ty_range | c_daterange | daterange | null | NULL | refused | [{"message": "Field \\"cDaterange\\" of type \\"DateRange\\" must have a selection of subfields. Di… |
| ty_multirange | c_int4multirange | int4multirange | two | {[1,3),[5,7)} | refused | no field for column c_int4multirange |
| ty_multirange | c_int4multirange | int4multirange | empty | {} | refused | no field for column c_int4multirange |
| ty_multirange | c_int4multirange | int4multirange | unbounded | {(,)} | refused | no field for column c_int4multirange |
| ty_multirange | c_int4multirange | int4multirange | null | NULL | refused | no field for column c_int4multirange |
| ty_multirange | c_int8multirange | int8multirange | above_2_53 | {[9007199254740993,9007199254740995)} | refused | no field for column c_int8multirange |
| ty_multirange | c_int8multirange | int8multirange | null | NULL | refused | no field for column c_int8multirange |
| ty_multirange | c_nummultirange | nummultirange | two | {[0.5,1.5],[2,3]} | refused | no field for column c_nummultirange |
| ty_multirange | c_nummultirange | nummultirange | null | NULL | refused | no field for column c_nummultirange |
| ty_multirange | c_tsmultirange | tsmultirange | microseconds | {["2020-01-01 00:00:00.123456","2020-01-02 00:00:00")} | refused | no field for column c_tsmultirange |
| ty_multirange | c_tsmultirange | tsmultirange | null | NULL | refused | no field for column c_tsmultirange |
| ty_multirange | c_tstzmultirange | tstzmultirange | offsets | {["2019-12-31 19:00:00-05","2020-01-01 13:30:00-05")} | refused | no field for column c_tstzmultirange |
| ty_multirange | c_tstzmultirange | tstzmultirange | null | NULL | refused | no field for column c_tstzmultirange |
| ty_multirange | c_datemultirange | datemultirange | two | {[2024-01-01,2024-01-05),[2024-02-01,2024-02-03)} | refused | no field for column c_datemultirange |
| ty_multirange | c_datemultirange | datemultirange | null | NULL | refused | no field for column c_datemultirange |
| ty_system | c_aclitem | aclitem | grant | provisa=arwdDxt/provisa | refused | no field for column c_aclitem |
| ty_system | c_aclitem | aclitem | null | NULL | refused | no field for column c_aclitem |
| ty_system | c_int2vector | int2vector | three | 1 2 3 | refused | no field for column c_int2vector |
| ty_system | c_int2vector | int2vector | empty |  | refused | no field for column c_int2vector |
| ty_system | c_int2vector | int2vector | null | NULL | refused | no field for column c_int2vector |
| ty_system | c_oidvector | oidvector | three | 1 2 3 | refused | no field for column c_oidvector |
| ty_system | c_oidvector | oidvector | empty |  | refused | no field for column c_oidvector |
| ty_system | c_oidvector | oidvector | null | NULL | refused | no field for column c_oidvector |
| ty_system | c_tid | tid | first | (0,1) | refused | no field for column c_tid |
| ty_system | c_tid | tid | max | (4294967295,65535) | refused | no field for column c_tid |
| ty_system | c_tid | tid | null | NULL | refused | no field for column c_tid |
| ty_system | c_pg_lsn | pg_lsn | mixed | 16/B374D848 | refused | no field for column c_pg_lsn |
| ty_system | c_pg_lsn | pg_lsn | zero | 0/0 | refused | no field for column c_pg_lsn |
| ty_system | c_pg_lsn | pg_lsn | max | FFFFFFFF/FFFFFFFF | refused | no field for column c_pg_lsn |
| ty_system | c_pg_lsn | pg_lsn | null | NULL | refused | no field for column c_pg_lsn |
| ty_system | c_pg_snapshot | pg_snapshot | running | 10:20:10,14,15 | refused | no field for column c_pg_snapshot |
| ty_system | c_pg_snapshot | pg_snapshot | none | 1:1: | refused | no field for column c_pg_snapshot |
| ty_system | c_pg_snapshot | pg_snapshot | null | NULL | refused | no field for column c_pg_snapshot |
| ty_system | c_txid_snapshot | txid_snapshot | running | 10:20:10,14,15 | refused | no field for column c_txid_snapshot |
| ty_system | c_txid_snapshot | txid_snapshot | null | NULL | refused | no field for column c_txid_snapshot |
| ty_system | c_refcursor | refcursor | named | cursor_1 | refused | no field for column c_refcursor |
| ty_system | c_refcursor | refcursor | empty |  | refused | no field for column c_refcursor |
| ty_system | c_refcursor | refcursor | null | NULL | refused | no field for column c_refcursor |
| ty_system | c_regclass | regclass | catalog | pg_class | exact |  |
| ty_system | c_regclass | regclass | null | NULL | exact |  |
| ty_system | c_regcollation | regcollation | default | "default" | refused | no field for column c_regcollation |
| ty_system | c_regcollation | regcollation | null | NULL | refused | no field for column c_regcollation |
| ty_system | c_regconfig | regconfig | english | english | exact |  |
| ty_system | c_regconfig | regconfig | null | NULL | exact |  |
| ty_system | c_regdictionary | regdictionary | simple | simple | exact |  |
| ty_system | c_regdictionary | regdictionary | null | NULL | exact |  |
| ty_system | c_regnamespace | regnamespace | catalog | pg_catalog | exact |  |
| ty_system | c_regnamespace | regnamespace | null | NULL | exact |  |
| ty_system | c_regoper | regoper | cube_root | \|\|/ | exact |  |
| ty_system | c_regoper | regoper | null | NULL | exact |  |
| ty_system | c_regoperator | regoperator | plus | +(integer,integer) | exact |  |
| ty_system | c_regoperator | regoperator | null | NULL | exact |  |
| ty_system | c_regproc | regproc | now | now | exact |  |
| ty_system | c_regproc | regproc | null | NULL | exact |  |
| ty_system | c_regprocedure | regprocedure | now | now() | exact |  |
| ty_system | c_regprocedure | regprocedure | null | NULL | exact |  |
| ty_system | c_regrole | regrole | current | provisa | exact |  |
| ty_system | c_regrole | regrole | null | NULL | exact |  |
| ty_system | c_regtype | regtype | integer | integer | exact |  |
| ty_system | c_regtype | regtype | null | NULL | exact |  |
| ty_system | c_pg_node_tree | pg_node_tree | null | NULL | refused | no field for column c_pg_node_tree |
| ty_system | c_pg_ndistinct | pg_ndistinct | null | NULL | refused | no field for column c_pg_ndistinct |
| ty_system | c_pg_dependencies | pg_dependencies | null | NULL | refused | no field for column c_pg_dependencies |
| ty_system | c_pg_mcv_list | pg_mcv_list | null | NULL | refused | no field for column c_pg_mcv_list |
| ty_system | c_pg_brin_bloom_summary | pg_brin_bloom_summary | null | NULL | refused | no field for column c_pg_brin_bloom_summary |
| ty_system | c_pg_brin_minmax_multi_summary | pg_brin_minmax_multi_summary | null | NULL | refused | no field for column c_pg_brin_minmax_multi_summary |
| ty_enum | c_enum | bench_mood | plain | sad | refused | no field for column c_enum |
| ty_enum | c_enum | bench_mood | comma | a,b | refused | no field for column c_enum |
| ty_enum | c_enum | bench_mood | quote | quo"te | refused | no field for column c_enum |
| ty_enum | c_enum | bench_mood | space | with space | refused | no field for column c_enum |
| ty_enum | c_enum | bench_mood | braces | {br} | refused | no field for column c_enum |
| ty_enum | c_enum | bench_mood | null | NULL | refused | no field for column c_enum |
| ty_composite | c_pair | bench_pair | plain | (1,x) | refused | [{"message": "Field \\"cPair\\" of type \\"BenchPair\\" must have a selection of subfields. Did you… |
| ty_composite | c_pair | bench_pair | null_field_and_punctuation | (,"a,b ""q"" (p)") | refused | [{"message": "Field \\"cPair\\" of type \\"BenchPair\\" must have a selection of subfields. Did you… |
| ty_composite | c_pair | bench_pair | all_null_fields | (,) | refused | [{"message": "Field \\"cPair\\" of type \\"BenchPair\\" must have a selection of subfields. Did you… |
| ty_composite | c_pair | bench_pair | null | NULL | refused | [{"message": "Field \\"cPair\\" of type \\"BenchPair\\" must have a selection of subfields. Did you… |
| ty_composite | c_nest | bench_nest | nested | ("(1,x)","{a,""b,c""}","2020-01-01 22:04:05.123456-05") | refused | [{"message": "Field \\"cNest\\" of type \\"BenchNest\\" must have a selection of subfields. Did you… |
| ty_composite | c_nest | bench_nest | null | NULL | refused | [{"message": "Field \\"cNest\\" of type \\"BenchNest\\" must have a selection of subfields. Did you… |
| ty_domain | c_posint | bench_posint | max | 2147483647 | exact |  |
| ty_domain | c_posint | bench_posint | one | 1 | exact |  |
| ty_domain | c_posint | bench_posint | null | NULL | exact |  |
| ty_domain | c_code | bench_code | letters | ABC | exact |  |
| ty_domain | c_code | bench_code | null | NULL | exact |  |
| ty_domain | c_price | bench_price | cents | 12.30 | exact |  |
| ty_domain | c_price | bench_price | big | 9999999999.99 | exact |  |
| ty_domain | c_price | bench_price | null | NULL | exact |  |
| ty_domain | c_instant | bench_instant | microseconds | 2020-01-01 22:04:05.123456-05 | changed | "2020-01-01T22:04:05.123456-05:00" |
| ty_domain | c_instant | bench_instant | infinity | infinity | changed | null |
| ty_domain | c_instant | bench_instant | null | NULL | exact |  |
| ty_domain | c_doc | bench_doc | object | {"a": null, "b": 1} | exact |  |
| ty_domain | c_doc | bench_doc | null | NULL | exact |  |
| ty_array | c_int4_arr | _int4 | empty | {} | refused | no query field for table ty_array |
| ty_array | c_int4_arr | _int4 | three | {1,2,3} | refused | no query field for table ty_array |
| ty_array | c_int4_arr | _int4 | null_element | {1,NULL,3} | refused | no query field for table ty_array |
| ty_array | c_int4_arr | _int4 | only_null | {NULL} | refused | no query field for table ty_array |
| ty_array | c_int4_arr | _int4 | two_d | {{1,2},{3,4}} | refused | no query field for table ty_array |
| ty_array | c_int4_arr | _int4 | two_by_three | {{1,2,3},{4,5,6}} | refused | no query field for table ty_array |
| ty_array | c_int4_arr | _int4 | lower_bound_2 | [2:3]={5,6} | refused | no query field for table ty_array |
| ty_array | c_int4_arr | _int4 | lower_bound_0_2d | [0:1][0:1]={{1,2},{3,4}} | refused | no query field for table ty_array |
| ty_array | c_int4_arr | _int4 | overlap_probe | {3,4,5} | refused | no query field for table ty_array |
| ty_array | c_int4_arr | _int4 | null | NULL | refused | no query field for table ty_array |
| ty_array | c_int8_arr | _int8 | above_2_53 | {9007199254740993,-9223372036854775808} | refused | no query field for table ty_array |
| ty_array | c_int8_arr | _int8 | null | NULL | refused | no query field for table ty_array |
| ty_array | c_text_arr | _text | empty | {} | refused | no query field for table ty_array |
| ty_array | c_text_arr | _text | plain | {a,b} | refused | no query field for table ty_array |
| ty_array | c_text_arr | _text | punctuation | {"a,b","with \\"quotes\\"","{braces}","back\\\\slash"," lead ","","NULL",NULL} | refused | no query field for table ty_array |
| ty_array | c_text_arr | _text | two_d | {{a,b},{c,d}} | refused | no query field for table ty_array |
| ty_array | c_text_arr | _text | lower_bound_3 | [3:4]={x,y} | refused | no query field for table ty_array |
| ty_array | c_text_arr | _text | null | NULL | refused | no query field for table ty_array |
| ty_array | c_timestamptz_arr | _timestamptz | empty | {} | refused | no query field for table ty_array |
| ty_array | c_timestamptz_arr | _timestamptz | edges | {"2020-01-01 22:04:05.123456-05",infinity,-infinity,NULL} | refused | no query field for table ty_array |
| ty_array | c_timestamptz_arr | _timestamptz | dst | {"2024-03-10 01:59:59.999999-05","2024-11-03 01:00:00-05"} | refused | no query field for table ty_array |
| ty_array | c_timestamptz_arr | _timestamptz | null | NULL | refused | no query field for table ty_array |
| ty_array | c_timestamp_arr | _timestamp | edges | {"2020-01-02 03:04:05.123456",infinity,NULL} | refused | no query field for table ty_array |
| ty_array | c_timestamp_arr | _timestamp | null | NULL | refused | no query field for table ty_array |
| ty_array | c_date_arr | _date | edges | {2024-02-29,infinity,"0044-03-15 BC",NULL} | refused | no query field for table ty_array |
| ty_array | c_date_arr | _date | null | NULL | refused | no query field for table ty_array |
| ty_array | c_jsonb_arr | _jsonb | empty | {} | refused | no query field for table ty_array |
| ty_array | c_jsonb_arr | _jsonb | mixed | {"{\\"a\\": 1}","null",NULL,"[1, 2]"} | refused | no query field for table ty_array |
| ty_array | c_jsonb_arr | _jsonb | null | NULL | refused | no query field for table ty_array |
| ty_array | c_json_arr | _json | mixed | {"{\\"b\\":1,\\"a\\":2}","null",NULL} | refused | no query field for table ty_array |
| ty_array | c_json_arr | _json | null | NULL | refused | no query field for table ty_array |
| ty_array | c_numeric_arr | _numeric | edges | {1.10,NaN,Infinity,123456789012345678901234567890.123456789012345678901234567890,NULL} | refused | no query field for table ty_array |
| ty_array | c_numeric_arr | _numeric | null | NULL | refused | no query field for table ty_array |
| ty_array | c_float8_arr | _float8 | edges | {NaN,Infinity,-Infinity,0.1,NULL} | refused | no query field for table ty_array |
| ty_array | c_float8_arr | _float8 | null | NULL | refused | no query field for table ty_array |
| ty_array | c_enum_arr | _bench_mood | empty | {} | refused | no query field for table ty_array |
| ty_array | c_enum_arr | _bench_mood | labels | {sad,"a,b","quo\\"te","{br}",NULL} | refused | no query field for table ty_array |
| ty_array | c_enum_arr | _bench_mood | null | NULL | refused | no query field for table ty_array |
| ty_array | c_bool_arr | _bool | mixed | {t,f,NULL} | refused | no query field for table ty_array |
| ty_array | c_bool_arr | _bool | null | NULL | refused | no query field for table ty_array |
| ty_array | c_bytea_arr | _bytea | mixed | {"\\\\xdead","\\\\x",NULL} | refused | no query field for table ty_array |
| ty_array | c_bytea_arr | _bytea | null | NULL | refused | no query field for table ty_array |
| ty_array | c_uuid_arr | _uuid | two | {a0eebc99-9c0b-4ef8-bb6d-6bb9bd380a11,NULL} | refused | no query field for table ty_array |
| ty_array | c_uuid_arr | _uuid | null | NULL | refused | no query field for table ty_array |
| ty_array | c_interval_arr | _interval | mixed | {"1 year 2 mons 3 days 04:05:06.123456","-1 days",NULL} | refused | no query field for table ty_array |
| ty_array | c_interval_arr | _interval | null | NULL | refused | no query field for table ty_array |
| ty_array | c_inet_arr | _inet | mixed | {192.168.1.5/24,::1,NULL} | refused | no query field for table ty_array |
| ty_array | c_inet_arr | _inet | null | NULL | refused | no query field for table ty_array |
| ty_array | c_pair_arr | _bench_pair | mixed | {"(1,x)","(,\\"a,b\\")",NULL} | refused | no query field for table ty_array |
| ty_array | c_pair_arr | _bench_pair | null | NULL | refused | no query field for table ty_array |
| ty_array | c_range_arr | _int4range | mixed | {"[1,3)",empty,NULL} | refused | no query field for table ty_array |
| ty_array | c_range_arr | _int4range | null | NULL | refused | no query field for table ty_array |
| ty_array_each | a_bool | _bool | first_and_null | {t,NULL} | exact |  |
| ty_array_each | a_bool | _bool | empty | {} | exact |  |
| ty_array_each | a_bool | _bool | null | NULL | exact |  |
| ty_array_each | a_int2 | _int2 | first_and_null | {32767,NULL} | exact |  |
| ty_array_each | a_int2 | _int2 | empty | {} | exact |  |
| ty_array_each | a_int2 | _int2 | null | NULL | exact |  |
| ty_array_each | a_int4 | _int4 | first_and_null | {2147483647,NULL} | exact |  |
| ty_array_each | a_int4 | _int4 | empty | {} | exact |  |
| ty_array_each | a_int4 | _int4 | null | NULL | exact |  |
| ty_array_each | a_int8 | _int8 | first_and_null | {9007199254740993,NULL} | exact |  |
| ty_array_each | a_int8 | _int8 | empty | {} | exact |  |
| ty_array_each | a_int8 | _int8 | null | NULL | exact |  |
| ty_array_each | a_oid | _oid | first_and_null | {4294967295,NULL} | refused | [{"message": "An error occurred (logged with hash: '-nZiGp-2g6jQpbv7OLo-G5Kfvfs', id: 'TZZBZ7L4FG')… |
| ty_array_each | a_oid | _oid | empty | {} | refused | [{"message": "An error occurred (logged with hash: '-nZiGp-2g6jQpbv7OLo-G5Kfvfs', id: 'TZZBZ7L4FG')… |
| ty_array_each | a_oid | _oid | null | NULL | refused | [{"message": "An error occurred (logged with hash: '-nZiGp-2g6jQpbv7OLo-G5Kfvfs', id: 'TZZBZ7L4FG')… |
| ty_array_each | a_xid | _xid | first_and_null | {4294967295,NULL} | refused | no field for column a_xid |
| ty_array_each | a_xid | _xid | empty | {} | refused | no field for column a_xid |
| ty_array_each | a_xid | _xid | null | NULL | refused | no field for column a_xid |
| ty_array_each | a_xid8 | _xid8 | first_and_null | {18446744073709551615,NULL} | refused | no field for column a_xid8 |
| ty_array_each | a_xid8 | _xid8 | empty | {} | refused | no field for column a_xid8 |
| ty_array_each | a_xid8 | _xid8 | null | NULL | refused | no field for column a_xid8 |
| ty_array_each | a_cid | _cid | first_and_null | {4294967295,NULL} | refused | no field for column a_cid |
| ty_array_each | a_cid | _cid | empty | {} | refused | no field for column a_cid |
| ty_array_each | a_cid | _cid | null | NULL | refused | no field for column a_cid |
| ty_array_each | a_float4 | _float4 | first_and_null | {NaN,NULL} | refused | [{"message": "Float cannot represent non numeric value: NaN", "locations": [{"line": "1", "column":… |
| ty_array_each | a_float4 | _float4 | empty | {} | refused | [{"message": "Float cannot represent non numeric value: NaN", "locations": [{"line": "1", "column":… |
| ty_array_each | a_float4 | _float4 | null | NULL | refused | [{"message": "Float cannot represent non numeric value: NaN", "locations": [{"line": "1", "column":… |
| ty_array_each | a_float8 | _float8 | first_and_null | {NaN,NULL} | refused | [{"message": "Float cannot represent non numeric value: NaN", "locations": [{"line": "1", "column":… |
| ty_array_each | a_float8 | _float8 | empty | {} | refused | [{"message": "Float cannot represent non numeric value: NaN", "locations": [{"line": "1", "column":… |
| ty_array_each | a_float8 | _float8 | null | NULL | refused | [{"message": "Float cannot represent non numeric value: NaN", "locations": [{"line": "1", "column":… |
| ty_array_each | a_numeric | _numeric | first_and_null | {NaN,NULL} | exact |  |
| ty_array_each | a_numeric | _numeric | empty | {} | exact |  |
| ty_array_each | a_numeric | _numeric | null | NULL | exact |  |
| ty_array_each | a_numeric_20_5 | _numeric | first_and_null | {12345678901234.56789,NULL} | exact |  |
| ty_array_each | a_numeric_20_5 | _numeric | empty | {} | exact |  |
| ty_array_each | a_numeric_20_5 | _numeric | null | NULL | exact |  |
| ty_array_each | a_money | _money | first_and_null | {"$1,234.56",NULL} | changed | [1234.56, null] |
| ty_array_each | a_money | _money | empty | {} | exact |  |
| ty_array_each | a_money | _money | null | NULL | exact |  |
| ty_array_each | a_text | _text | first_and_null | {"",NULL} | exact |  |
| ty_array_each | a_text | _text | empty | {} | exact |  |
| ty_array_each | a_text | _text | null | NULL | exact |  |
| ty_array_each | a_varchar | _varchar | first_and_null | {abc,NULL} | exact |  |
| ty_array_each | a_varchar | _varchar | empty | {} | exact |  |
| ty_array_each | a_varchar | _varchar | null | NULL | exact |  |
| ty_array_each | a_varchar_10 | _varchar | first_and_null | {exactly10!,NULL} | exact |  |
| ty_array_each | a_varchar_10 | _varchar | empty | {} | exact |  |
| ty_array_each | a_varchar_10 | _varchar | null | NULL | exact |  |
| ty_array_each | a_bpchar | _bpchar | first_and_null | {"ab   ",NULL} | exact |  |
| ty_array_each | a_bpchar | _bpchar | empty | {} | exact |  |
| ty_array_each | a_bpchar | _bpchar | null | NULL | exact |  |
| ty_array_each | a_char | _char | first_and_null | {a,NULL} | exact |  |
| ty_array_each | a_char | _char | empty | {} | exact |  |
| ty_array_each | a_char | _char | null | NULL | exact |  |
| ty_array_each | a_name | _name | first_and_null | {pg_class,NULL} | exact |  |
| ty_array_each | a_name | _name | empty | {} | exact |  |
| ty_array_each | a_name | _name | null | NULL | exact |  |
| ty_array_each | a_bytea | _bytea | first_and_null | {"\\\\xdeadbeef",NULL} | changed | ["3q2+7w==", null] |
| ty_array_each | a_bytea | _bytea | empty | {} | exact |  |
| ty_array_each | a_bytea | _bytea | null | NULL | exact |  |
| ty_array_each | a_bit | _bit | first_and_null | {10101010,NULL} | exact |  |
| ty_array_each | a_bit | _bit | empty | {} | exact |  |
| ty_array_each | a_bit | _bit | null | NULL | exact |  |
| ty_array_each | a_varbit | _varbit | first_and_null | {101,NULL} | exact |  |
| ty_array_each | a_varbit | _varbit | empty | {} | exact |  |
| ty_array_each | a_varbit | _varbit | null | NULL | exact |  |
| ty_array_each | a_date | _date | first_and_null | {2024-02-29,NULL} | exact |  |
| ty_array_each | a_date | _date | empty | {} | exact |  |
| ty_array_each | a_date | _date | null | NULL | exact |  |
| ty_array_each | a_time | _time | first_and_null | {00:00:00,NULL} | changed | ["00:00:00.000000", null] |
| ty_array_each | a_time | _time | empty | {} | exact |  |
| ty_array_each | a_time | _time | null | NULL | exact |  |
| ty_array_each | a_timetz | _timetz | first_and_null | {12:34:56.123456+05:30,NULL} | changed | ["02:04:56.123456-05:00", null] |
| ty_array_each | a_timetz | _timetz | empty | {} | exact |  |
| ty_array_each | a_timetz | _timetz | null | NULL | exact |  |
| ty_array_each | a_timestamp | _timestamp | first_and_null | {"2020-01-02 03:04:05.123456",NULL} | changed | ["2020-01-02T03:04:05.123456", null] |
| ty_array_each | a_timestamp | _timestamp | empty | {} | exact |  |
| ty_array_each | a_timestamp | _timestamp | null | NULL | exact |  |
| ty_array_each | a_timestamptz | _timestamptz | first_and_null | {"2020-01-01 22:04:05.123456-05",NULL} | changed | ["2020-01-01T22:04:05.123456-05:00", null] |
| ty_array_each | a_timestamptz | _timestamptz | empty | {} | exact |  |
| ty_array_each | a_timestamptz | _timestamptz | null | NULL | exact |  |
| ty_array_each | a_interval | _interval | first_and_null | {"1 year 2 mons 3 days 04:05:06.123456",NULL} | refused | [{"message": "Field \\"aInterval\\" of type \\"[Interval]\\" must have a selection of subfields. Di… |
| ty_array_each | a_interval | _interval | empty | {} | refused | [{"message": "Field \\"aInterval\\" of type \\"[Interval]\\" must have a selection of subfields. Di… |
| ty_array_each | a_interval | _interval | null | NULL | refused | [{"message": "Field \\"aInterval\\" of type \\"[Interval]\\" must have a selection of subfields. Di… |
| ty_array_each | a_inet | _inet | first_and_null | {192.168.1.5/24,NULL} | exact |  |
| ty_array_each | a_inet | _inet | empty | {} | exact |  |
| ty_array_each | a_inet | _inet | null | NULL | exact |  |
| ty_array_each | a_cidr | _cidr | first_and_null | {10.0.0.0/8,NULL} | exact |  |
| ty_array_each | a_cidr | _cidr | empty | {} | exact |  |
| ty_array_each | a_cidr | _cidr | null | NULL | exact |  |
| ty_array_each | a_macaddr | _macaddr | first_and_null | {08:00:2b:01:02:03,NULL} | exact |  |
| ty_array_each | a_macaddr | _macaddr | empty | {} | exact |  |
| ty_array_each | a_macaddr | _macaddr | null | NULL | exact |  |
| ty_array_each | a_macaddr8 | _macaddr8 | first_and_null | {08:00:2b:01:02:03:04:05,NULL} | exact |  |
| ty_array_each | a_macaddr8 | _macaddr8 | empty | {} | exact |  |
| ty_array_each | a_macaddr8 | _macaddr8 | null | NULL | exact |  |
| ty_array_each | a_json | _json | first_and_null | {"{\\"b\\":1,\\"a\\":2}",NULL} | changed | [{"b": 1, "a": 2}, null] |
| ty_array_each | a_json | _json | empty | {} | exact |  |
| ty_array_each | a_json | _json | null | NULL | exact |  |
| ty_array_each | a_jsonb | _jsonb | first_and_null | {"{\\"a\\": 2, \\"bb\\": 1, \\"ccc\\": 3}",NULL} | exact |  |
| ty_array_each | a_jsonb | _jsonb | empty | {} | exact |  |
| ty_array_each | a_jsonb | _jsonb | null | NULL | exact |  |
| ty_array_each | a_jsonpath | _jsonpath | first_and_null | {"$.\\"a\\"[*]?(@ > 1)",NULL} | exact |  |
| ty_array_each | a_jsonpath | _jsonpath | empty | {} | exact |  |
| ty_array_each | a_jsonpath | _jsonpath | null | NULL | exact |  |
| ty_array_each | a_uuid | _uuid | first_and_null | {00000000-0000-0000-0000-000000000000,NULL} | exact |  |
| ty_array_each | a_uuid | _uuid | empty | {} | exact |  |
| ty_array_each | a_uuid | _uuid | null | NULL | exact |  |
| ty_array_each | a_xml | _xml | first_and_null | {"<a b=\\"1\\">x &amp; y</a>",NULL} | exact |  |
| ty_array_each | a_xml | _xml | empty | {} | exact |  |
| ty_array_each | a_xml | _xml | null | NULL | exact |  |
| ty_array_each | a_point | _point | first_and_null | {"(1,2)",NULL} | refused | [{"message": "Field \\"aPoint\\" of type \\"[Point]\\" must have a selection of subfields. Did you … |
| ty_array_each | a_point | _point | empty | {} | refused | [{"message": "Field \\"aPoint\\" of type \\"[Point]\\" must have a selection of subfields. Did you … |
| ty_array_each | a_point | _point | null | NULL | refused | [{"message": "Field \\"aPoint\\" of type \\"[Point]\\" must have a selection of subfields. Did you … |
| ty_array_each | a_line | _line | first_and_null | {"{1,2,3}",NULL} | refused | [{"message": "Field \\"aLine\\" of type \\"[Line]\\" must have a selection of subfields. Did you me… |
| ty_array_each | a_line | _line | empty | {} | refused | [{"message": "Field \\"aLine\\" of type \\"[Line]\\" must have a selection of subfields. Did you me… |
| ty_array_each | a_line | _line | null | NULL | refused | [{"message": "Field \\"aLine\\" of type \\"[Line]\\" must have a selection of subfields. Did you me… |
| ty_array_each | a_lseg | _lseg | first_and_null | {"[(0,0),(1,1)]",NULL} | refused | [{"message": "Field \\"aLseg\\" of type \\"[LineSegment]\\" must have a selection of subfields. Did… |
| ty_array_each | a_lseg | _lseg | empty | {} | refused | [{"message": "Field \\"aLseg\\" of type \\"[LineSegment]\\" must have a selection of subfields. Did… |
| ty_array_each | a_lseg | _lseg | null | NULL | refused | [{"message": "Field \\"aLseg\\" of type \\"[LineSegment]\\" must have a selection of subfields. Did… |
| ty_array_each | a_box | _box | first_and_null | {(1,1),(0,0);NULL} | refused | [{"message": "Field \\"aBox\\" of type \\"[Box]\\" must have a selection of subfields. Did you mean… |
| ty_array_each | a_box | _box | empty | {} | refused | [{"message": "Field \\"aBox\\" of type \\"[Box]\\" must have a selection of subfields. Did you mean… |
| ty_array_each | a_box | _box | null | NULL | refused | [{"message": "Field \\"aBox\\" of type \\"[Box]\\" must have a selection of subfields. Did you mean… |
| ty_array_each | a_path | _path | first_and_null | {"((0,0),(1,1),(2,0))",NULL} | refused | [{"message": "Field \\"aPath\\" of type \\"[Path]\\" must have a selection of subfields. Did you me… |
| ty_array_each | a_path | _path | empty | {} | refused | [{"message": "Field \\"aPath\\" of type \\"[Path]\\" must have a selection of subfields. Did you me… |
| ty_array_each | a_path | _path | null | NULL | refused | [{"message": "Field \\"aPath\\" of type \\"[Path]\\" must have a selection of subfields. Did you me… |
| ty_array_each | a_polygon | _polygon | first_and_null | {"((0,0),(1,1),(1,0))",NULL} | refused | [{"message": "Field \\"aPolygon\\" of type \\"[Polygon]\\" must have a selection of subfields. Did … |
| ty_array_each | a_polygon | _polygon | empty | {} | refused | [{"message": "Field \\"aPolygon\\" of type \\"[Polygon]\\" must have a selection of subfields. Did … |
| ty_array_each | a_polygon | _polygon | null | NULL | refused | [{"message": "Field \\"aPolygon\\" of type \\"[Polygon]\\" must have a selection of subfields. Did … |
| ty_array_each | a_circle | _circle | first_and_null | {"<(1,1),5>",NULL} | refused | [{"message": "Field \\"aCircle\\" of type \\"[Circle]\\" must have a selection of subfields. Did yo… |
| ty_array_each | a_circle | _circle | empty | {} | refused | [{"message": "Field \\"aCircle\\" of type \\"[Circle]\\" must have a selection of subfields. Did yo… |
| ty_array_each | a_circle | _circle | null | NULL | refused | [{"message": "Field \\"aCircle\\" of type \\"[Circle]\\" must have a selection of subfields. Did yo… |
| ty_array_each | a_tsvector | _tsvector | first_and_null | {"'a':1 'b':2,3 'c'",NULL} | refused | no field for column a_tsvector |
| ty_array_each | a_tsvector | _tsvector | empty | {} | refused | no field for column a_tsvector |
| ty_array_each | a_tsvector | _tsvector | null | NULL | refused | no field for column a_tsvector |
| ty_array_each | a_tsquery | _tsquery | first_and_null | {"'fat' & 'rat'",NULL} | refused | no field for column a_tsquery |
| ty_array_each | a_tsquery | _tsquery | empty | {} | refused | no field for column a_tsquery |
| ty_array_each | a_tsquery | _tsquery | null | NULL | refused | no field for column a_tsquery |
| ty_array_each | a_gtsvector | _gtsvector | first_and_null | {NULL,NULL} | refused | no field for column a_gtsvector |
| ty_array_each | a_gtsvector | _gtsvector | empty | {} | refused | no field for column a_gtsvector |
| ty_array_each | a_gtsvector | _gtsvector | null | NULL | refused | no field for column a_gtsvector |
| ty_array_each | a_int4range | _int4range | first_and_null | {"[1,10)",NULL} | refused | [{"message": "Field \\"aInt4Range\\" of type \\"[IntRange]\\" must have a selection of subfields. D… |
| ty_array_each | a_int4range | _int4range | empty | {} | refused | [{"message": "Field \\"aInt4Range\\" of type \\"[IntRange]\\" must have a selection of subfields. D… |
| ty_array_each | a_int4range | _int4range | null | NULL | refused | [{"message": "Field \\"aInt4Range\\" of type \\"[IntRange]\\" must have a selection of subfields. D… |
| ty_array_each | a_int8range | _int8range | first_and_null | {"[9007199254740993,9223372036854775807)",NULL} | refused | [{"message": "Field \\"aInt8Range\\" of type \\"[BigIntRange]\\" must have a selection of subfields… |
| ty_array_each | a_int8range | _int8range | empty | {} | refused | [{"message": "Field \\"aInt8Range\\" of type \\"[BigIntRange]\\" must have a selection of subfields… |
| ty_array_each | a_int8range | _int8range | null | NULL | refused | [{"message": "Field \\"aInt8Range\\" of type \\"[BigIntRange]\\" must have a selection of subfields… |
| ty_array_each | a_numrange | _numrange | first_and_null | {"[0.5,1.5]",NULL} | refused | [{"message": "Field \\"aNumrange\\" of type \\"[BigFloatRange]\\" must have a selection of subfield… |
| ty_array_each | a_numrange | _numrange | empty | {} | refused | [{"message": "Field \\"aNumrange\\" of type \\"[BigFloatRange]\\" must have a selection of subfield… |
| ty_array_each | a_numrange | _numrange | null | NULL | refused | [{"message": "Field \\"aNumrange\\" of type \\"[BigFloatRange]\\" must have a selection of subfield… |
| ty_array_each | a_tsrange | _tsrange | first_and_null | {"[\\"2020-01-01 00:00:00.123456\\",infinity)",NULL} | refused | [{"message": "Field \\"aTsrange\\" of type \\"[DatetimeRange]\\" must have a selection of subfields… |
| ty_array_each | a_tsrange | _tsrange | empty | {} | refused | [{"message": "Field \\"aTsrange\\" of type \\"[DatetimeRange]\\" must have a selection of subfields… |
| ty_array_each | a_tsrange | _tsrange | null | NULL | refused | [{"message": "Field \\"aTsrange\\" of type \\"[DatetimeRange]\\" must have a selection of subfields… |
| ty_array_each | a_tstzrange | _tstzrange | first_and_null | {"[\\"2019-12-31 19:00:00-05\\",\\"2020-05-31 14:30:00-04\\")",NULL} | refused | [{"message": "Field \\"aTstzrange\\" of type \\"[DatetimeRange]\\" must have a selection of subfiel… |
| ty_array_each | a_tstzrange | _tstzrange | empty | {} | refused | [{"message": "Field \\"aTstzrange\\" of type \\"[DatetimeRange]\\" must have a selection of subfiel… |
| ty_array_each | a_tstzrange | _tstzrange | null | NULL | refused | [{"message": "Field \\"aTstzrange\\" of type \\"[DatetimeRange]\\" must have a selection of subfiel… |
| ty_array_each | a_daterange | _daterange | first_and_null | {"[2024-01-01,infinity)",NULL} | refused | [{"message": "Field \\"aDaterange\\" of type \\"[DateRange]\\" must have a selection of subfields. … |
| ty_array_each | a_daterange | _daterange | empty | {} | refused | [{"message": "Field \\"aDaterange\\" of type \\"[DateRange]\\" must have a selection of subfields. … |
| ty_array_each | a_daterange | _daterange | null | NULL | refused | [{"message": "Field \\"aDaterange\\" of type \\"[DateRange]\\" must have a selection of subfields. … |
| ty_array_each | a_int4multirange | _int4multirange | first_and_null | {"{[1,3),[5,7)}",NULL} | refused | no field for column a_int4multirange |
| ty_array_each | a_int4multirange | _int4multirange | empty | {} | refused | no field for column a_int4multirange |
| ty_array_each | a_int4multirange | _int4multirange | null | NULL | refused | no field for column a_int4multirange |
| ty_array_each | a_int8multirange | _int8multirange | first_and_null | {"{[9007199254740993,9007199254740995)}",NULL} | refused | no field for column a_int8multirange |
| ty_array_each | a_int8multirange | _int8multirange | empty | {} | refused | no field for column a_int8multirange |
| ty_array_each | a_int8multirange | _int8multirange | null | NULL | refused | no field for column a_int8multirange |
| ty_array_each | a_nummultirange | _nummultirange | first_and_null | {"{[0.5,1.5],[2,3]}",NULL} | refused | no field for column a_nummultirange |
| ty_array_each | a_nummultirange | _nummultirange | empty | {} | refused | no field for column a_nummultirange |
| ty_array_each | a_nummultirange | _nummultirange | null | NULL | refused | no field for column a_nummultirange |
| ty_array_each | a_tsmultirange | _tsmultirange | first_and_null | {"{[\\"2020-01-01 00:00:00.123456\\",\\"2020-01-02 00:00:00\\")}",NULL} | refused | no field for column a_tsmultirange |
| ty_array_each | a_tsmultirange | _tsmultirange | empty | {} | refused | no field for column a_tsmultirange |
| ty_array_each | a_tsmultirange | _tsmultirange | null | NULL | refused | no field for column a_tsmultirange |
| ty_array_each | a_tstzmultirange | _tstzmultirange | first_and_null | {"{[\\"2019-12-31 19:00:00-05\\",\\"2020-01-01 13:30:00-05\\")}",NULL} | refused | no field for column a_tstzmultirange |
| ty_array_each | a_tstzmultirange | _tstzmultirange | empty | {} | refused | no field for column a_tstzmultirange |
| ty_array_each | a_tstzmultirange | _tstzmultirange | null | NULL | refused | no field for column a_tstzmultirange |
| ty_array_each | a_datemultirange | _datemultirange | first_and_null | {"{[2024-01-01,2024-01-05),[2024-02-01,2024-02-03)}",NULL} | refused | no field for column a_datemultirange |
| ty_array_each | a_datemultirange | _datemultirange | empty | {} | refused | no field for column a_datemultirange |
| ty_array_each | a_datemultirange | _datemultirange | null | NULL | refused | no field for column a_datemultirange |
| ty_array_each | a_aclitem | _aclitem | first_and_null | {provisa=arwdDxt/provisa,NULL} | refused | no field for column a_aclitem |
| ty_array_each | a_aclitem | _aclitem | empty | {} | refused | no field for column a_aclitem |
| ty_array_each | a_aclitem | _aclitem | null | NULL | refused | no field for column a_aclitem |
| ty_array_each | a_tid | _tid | first_and_null | {"(0,1)",NULL} | refused | no field for column a_tid |
| ty_array_each | a_tid | _tid | empty | {} | refused | no field for column a_tid |
| ty_array_each | a_tid | _tid | null | NULL | refused | no field for column a_tid |
| ty_array_each | a_pg_lsn | _pg_lsn | first_and_null | {16/B374D848,NULL} | refused | no field for column a_pg_lsn |
| ty_array_each | a_pg_lsn | _pg_lsn | empty | {} | refused | no field for column a_pg_lsn |
| ty_array_each | a_pg_lsn | _pg_lsn | null | NULL | refused | no field for column a_pg_lsn |
| ty_array_each | a_pg_snapshot | _pg_snapshot | first_and_null | {"10:20:10,14,15",NULL} | refused | no field for column a_pg_snapshot |
| ty_array_each | a_pg_snapshot | _pg_snapshot | empty | {} | refused | no field for column a_pg_snapshot |
| ty_array_each | a_pg_snapshot | _pg_snapshot | null | NULL | refused | no field for column a_pg_snapshot |
| ty_array_each | a_txid_snapshot | _txid_snapshot | first_and_null | {"10:20:10,14,15",NULL} | refused | no field for column a_txid_snapshot |
| ty_array_each | a_txid_snapshot | _txid_snapshot | empty | {} | refused | no field for column a_txid_snapshot |
| ty_array_each | a_txid_snapshot | _txid_snapshot | null | NULL | refused | no field for column a_txid_snapshot |
| ty_array_each | a_refcursor | _refcursor | first_and_null | {cursor_1,NULL} | refused | no field for column a_refcursor |
| ty_array_each | a_refcursor | _refcursor | empty | {} | refused | no field for column a_refcursor |
| ty_array_each | a_refcursor | _refcursor | null | NULL | refused | no field for column a_refcursor |
| ty_array_each | a_regclass | _regclass | first_and_null | {pg_class,NULL} | exact |  |
| ty_array_each | a_regclass | _regclass | empty | {} | exact |  |
| ty_array_each | a_regclass | _regclass | null | NULL | exact |  |
| ty_array_each | a_regcollation | _regcollation | first_and_null | {"\\"default\\"",NULL} | refused | no field for column a_regcollation |
| ty_array_each | a_regcollation | _regcollation | empty | {} | refused | no field for column a_regcollation |
| ty_array_each | a_regcollation | _regcollation | null | NULL | refused | no field for column a_regcollation |
| ty_array_each | a_regconfig | _regconfig | first_and_null | {english,NULL} | exact |  |
| ty_array_each | a_regconfig | _regconfig | empty | {} | exact |  |
| ty_array_each | a_regconfig | _regconfig | null | NULL | exact |  |
| ty_array_each | a_regdictionary | _regdictionary | first_and_null | {simple,NULL} | exact |  |
| ty_array_each | a_regdictionary | _regdictionary | empty | {} | exact |  |
| ty_array_each | a_regdictionary | _regdictionary | null | NULL | exact |  |
| ty_array_each | a_regnamespace | _regnamespace | first_and_null | {pg_catalog,NULL} | exact |  |
| ty_array_each | a_regnamespace | _regnamespace | empty | {} | exact |  |
| ty_array_each | a_regnamespace | _regnamespace | null | NULL | exact |  |
| ty_array_each | a_regoper | _regoper | first_and_null | {\|\|/,NULL} | exact |  |
| ty_array_each | a_regoper | _regoper | empty | {} | exact |  |
| ty_array_each | a_regoper | _regoper | null | NULL | exact |  |
| ty_array_each | a_regoperator | _regoperator | first_and_null | {"+(integer,integer)",NULL} | exact |  |
| ty_array_each | a_regoperator | _regoperator | empty | {} | exact |  |
| ty_array_each | a_regoperator | _regoperator | null | NULL | exact |  |
| ty_array_each | a_regproc | _regproc | first_and_null | {now,NULL} | exact |  |
| ty_array_each | a_regproc | _regproc | empty | {} | exact |  |
| ty_array_each | a_regproc | _regproc | null | NULL | exact |  |
| ty_array_each | a_regprocedure | _regprocedure | first_and_null | {now(),NULL} | exact |  |
| ty_array_each | a_regprocedure | _regprocedure | empty | {} | exact |  |
| ty_array_each | a_regprocedure | _regprocedure | null | NULL | exact |  |
| ty_array_each | a_regrole | _regrole | first_and_null | {provisa,NULL} | exact |  |
| ty_array_each | a_regrole | _regrole | empty | {} | exact |  |
| ty_array_each | a_regrole | _regrole | null | NULL | exact |  |
| ty_array_each | a_regtype | _regtype | first_and_null | {integer,NULL} | exact |  |
| ty_array_each | a_regtype | _regtype | empty | {} | exact |  |
| ty_array_each | a_regtype | _regtype | null | NULL | exact |  |
| ty_array_each | a_enum | _bench_mood | first_and_null | {sad,NULL} | refused | no field for column a_enum |
| ty_array_each | a_enum | _bench_mood | empty | {} | refused | no field for column a_enum |
| ty_array_each | a_enum | _bench_mood | null | NULL | refused | no field for column a_enum |
| ty_array_each | a_pair | _bench_pair | first_and_null | {"(1,x)",NULL} | refused | [{"message": "Field \\"aPair\\" of type \\"[BenchPair]\\" must have a selection of subfields. Did y… |
| ty_array_each | a_pair | _bench_pair | empty | {} | refused | [{"message": "Field \\"aPair\\" of type \\"[BenchPair]\\" must have a selection of subfields. Did y… |
| ty_array_each | a_pair | _bench_pair | null | NULL | refused | [{"message": "Field \\"aPair\\" of type \\"[BenchPair]\\" must have a selection of subfields. Did y… |
| ty_array_each | a_nest | _bench_nest | first_and_null | {"(\\"(1,x)\\",\\"{a,\\"\\"b,c\\"\\"}\\",\\"2020-01-01 22:04:05.123456-05\\")",NULL} | refused | [{"message": "Field \\"aNest\\" of type \\"[BenchNest]\\" must have a selection of subfields. Did y… |
| ty_array_each | a_nest | _bench_nest | empty | {} | refused | [{"message": "Field \\"aNest\\" of type \\"[BenchNest]\\" must have a selection of subfields. Did y… |
| ty_array_each | a_nest | _bench_nest | null | NULL | refused | [{"message": "Field \\"aNest\\" of type \\"[BenchNest]\\" must have a selection of subfields. Did y… |
| ty_array_each | a_posint | _bench_posint | first_and_null | {2147483647,NULL} | exact |  |
| ty_array_each | a_posint | _bench_posint | empty | {} | exact |  |
| ty_array_each | a_posint | _bench_posint | null | NULL | exact |  |
| ty_array_each | a_code | _bench_code | first_and_null | {ABC,NULL} | exact |  |
| ty_array_each | a_code | _bench_code | empty | {} | exact |  |
| ty_array_each | a_code | _bench_code | null | NULL | exact |  |
| ty_array_each | a_price | _bench_price | first_and_null | {12.30,NULL} | exact |  |
| ty_array_each | a_price | _bench_price | empty | {} | exact |  |
| ty_array_each | a_price | _bench_price | null | NULL | exact |  |
| ty_array_each | a_instant | _bench_instant | first_and_null | {"2020-01-01 22:04:05.123456-05",NULL} | changed | ["2020-01-01T22:04:05.123456-05:00", null] |
| ty_array_each | a_instant | _bench_instant | empty | {} | exact |  |
| ty_array_each | a_instant | _bench_instant | null | NULL | exact |  |
| ty_array_each | a_doc | _bench_doc | first_and_null | {"{\\"a\\": null, \\"b\\": 1}",NULL} | exact |  |
| ty_array_each | a_doc | _bench_doc | empty | {} | exact |  |
| ty_array_each | a_doc | _bench_doc | null | NULL | exact |  |

#### Filters

##### Equality on each type: 0 exact, 0 wrong rows, 103 not expressible

| case | filter | grade | detail |
|---|---|---|---|
| eq:ty_integer.c_bool | c_bool = t | not expressible | no filter field for the column |
| eq:ty_integer.c_int2 | c_int2 = 32767 | not expressible | no filter field for the column |
| eq:ty_integer.c_int4 | c_int4 = 2147483647 | not expressible | no filter field for the column |
| eq:ty_integer.c_int8 | c_int8 = 9007199254740993 | not expressible | no filter field for the column |
| eq:ty_integer.c_oid | c_oid = 4294967295 | not expressible | no filter field for the column |
| eq:ty_integer.c_xid | c_xid = 4294967295 | not expressible | no field for column c_xid |
| eq:ty_integer.c_xid8 | c_xid8 = 18446744073709551615 | not expressible | no field for column c_xid8 |
| eq:ty_integer.c_cid | c_cid = 4294967295 | not expressible | no field for column c_cid |
| eq:ty_number.c_float4 | c_float4 = NaN | not expressible | no filter field for the column |
| eq:ty_number.c_float8 | c_float8 = NaN | not expressible | no filter field for the column |
| eq:ty_number.c_numeric | c_numeric = NaN | not expressible | no filter field for the column |
| eq:ty_number.c_numeric_20_5 | c_numeric_20_5 = 12345678901234.56789 | not expressible | no filter field for the column |
| eq:ty_number.c_money | c_money = $1,234.56 | not expressible | no filter field for the column |
| eq:ty_text.c_text | c_text =  | not expressible | no filter field for the column |
| eq:ty_text.c_varchar | c_varchar = abc | not expressible | no filter field for the column |
| eq:ty_text.c_varchar_10 | c_varchar_10 = exactly10! | not expressible | no filter field for the column |
| eq:ty_text.c_bpchar | c_bpchar = ab    | not expressible | no filter field for the column |
| eq:ty_text.c_char | c_char = a | not expressible | no filter field for the column |
| eq:ty_text.c_name | c_name = pg_class | not expressible | no filter field for the column |
| eq:ty_binary.c_bytea | c_bytea = \\xdeadbeef | not expressible | no query field for table ty_binary |
| eq:ty_binary.c_bit | c_bit = 10101010 | not expressible | no query field for table ty_binary |
| eq:ty_binary.c_varbit | c_varbit = 101 | not expressible | no query field for table ty_binary |
| eq:ty_datetime.c_date | c_date = 2024-02-29 | not expressible | no filter field for the column |
| eq:ty_datetime.c_time | c_time = 00:00:00 | not expressible | no filter field for the column |
| eq:ty_datetime.c_timetz | c_timetz = 12:34:56.123456+05:30 | not expressible | no filter field for the column |
| eq:ty_datetime.c_timestamp | c_timestamp = 2020-01-02 03:04:05.123456 | not expressible | no filter field for the column |
| eq:ty_datetime.c_timestamptz | c_timestamptz = 2020-01-01 22:04:05.123456-05 | not expressible | no filter field for the column |
| eq:ty_datetime.c_interval | c_interval = 1 year 2 mons 3 days 04:05:06.123456 | not expressible | no filter field for the column |
| eq:ty_network.c_inet | c_inet = 192.168.1.5/24 | not expressible | no filter field for the column |
| eq:ty_network.c_cidr | c_cidr = 10.0.0.0/8 | not expressible | no filter field for the column |
| eq:ty_network.c_macaddr | c_macaddr = 08:00:2b:01:02:03 | not expressible | no filter field for the column |
| eq:ty_network.c_macaddr8 | c_macaddr8 = 08:00:2b:01:02:03:04:05 | not expressible | no filter field for the column |
| eq:ty_json.c_json | c_json = {"b":1,"a":2} | not expressible | no filter field for the column |
| eq:ty_json.c_jsonb | c_jsonb = {"a": 2, "bb": 1, "ccc": 3} | not expressible | no filter field for the column |
| eq:ty_json.c_jsonpath | c_jsonpath = $."a"[*]?(@ > 1) | not expressible | no filter field for the column |
| eq:ty_uuid_xml.c_uuid | c_uuid = 00000000-0000-0000-0000-000000000000 | not expressible | no filter field for the column |
| eq:ty_uuid_xml.c_xml | c_xml = <a b="1">x &amp; y</a> | not expressible | no filter field for the column |
| eq:ty_geometric.c_point | c_point = (1,2) | not expressible | no filter field for the column |
| eq:ty_geometric.c_line | c_line = {1,2,3} | not expressible | no filter field for the column |
| eq:ty_geometric.c_lseg | c_lseg = [(0,0),(1,1)] | not expressible | no filter field for the column |
| eq:ty_geometric.c_box | c_box = (1,1),(0,0) | not expressible | no filter field for the column |
| eq:ty_geometric.c_path | c_path = ((0,0),(1,1),(2,0)) | not expressible | no filter field for the column |
| eq:ty_geometric.c_polygon | c_polygon = ((0,0),(1,1),(1,0)) | not expressible | no filter field for the column |
| eq:ty_geometric.c_circle | c_circle = <(1,1),5> | not expressible | no filter field for the column |
| eq:ty_textsearch.c_tsvector | c_tsvector = 'a':1 'b':2,3 'c' | not expressible | no field for column c_tsvector |
| eq:ty_textsearch.c_tsquery | c_tsquery = 'fat' & 'rat' | not expressible | no field for column c_tsquery |
| eq:ty_range.c_int4range | c_int4range = [1,10) | not expressible | no filter field for the column |
| eq:ty_range.c_int8range | c_int8range = [9007199254740993,9223372036854775807) | not expressible | no filter field for the column |
| eq:ty_range.c_numrange | c_numrange = [0.5,1.5] | not expressible | no filter field for the column |
| eq:ty_range.c_tsrange | c_tsrange = ["2020-01-01 00:00:00.123456",infinity) | not expressible | no filter field for the column |
| eq:ty_range.c_tstzrange | c_tstzrange = ["2019-12-31 19:00:00-05","2020-05-31 1… | not expressible | no filter field for the column |
| eq:ty_range.c_daterange | c_daterange = [2024-01-01,infinity) | not expressible | no filter field for the column |
| eq:ty_multirange.c_int4multirange | c_int4multirange = {[1,3),[5,7)} | not expressible | no field for column c_int4multirange |
| eq:ty_multirange.c_int8multirange | c_int8multirange = {[9007199254740993,9007199254740995)} | not expressible | no field for column c_int8multirange |
| eq:ty_multirange.c_nummultirange | c_nummultirange = {[0.5,1.5],[2,3]} | not expressible | no field for column c_nummultirange |
| eq:ty_multirange.c_tsmultirange | c_tsmultirange = {["2020-01-01 00:00:00.123456","2020-01… | not expressible | no field for column c_tsmultirange |
| eq:ty_multirange.c_tstzmultirange | c_tstzmultirange = {["2019-12-31 19:00:00-05","2020-01-01 … | not expressible | no field for column c_tstzmultirange |
| eq:ty_multirange.c_datemultirange | c_datemultirange = {[2024-01-01,2024-01-05),[2024-02-01,20… | not expressible | no field for column c_datemultirange |
| eq:ty_system.c_aclitem | c_aclitem = provisa=arwdDxt/provisa | not expressible | no field for column c_aclitem |
| eq:ty_system.c_int2vector | c_int2vector = 1 2 3 | not expressible | no field for column c_int2vector |
| eq:ty_system.c_oidvector | c_oidvector = 1 2 3 | not expressible | no field for column c_oidvector |
| eq:ty_system.c_tid | c_tid = (0,1) | not expressible | no field for column c_tid |
| eq:ty_system.c_pg_lsn | c_pg_lsn = 16/B374D848 | not expressible | no field for column c_pg_lsn |
| eq:ty_system.c_pg_snapshot | c_pg_snapshot = 10:20:10,14,15 | not expressible | no field for column c_pg_snapshot |
| eq:ty_system.c_txid_snapshot | c_txid_snapshot = 10:20:10,14,15 | not expressible | no field for column c_txid_snapshot |
| eq:ty_system.c_refcursor | c_refcursor = cursor_1 | not expressible | no field for column c_refcursor |
| eq:ty_system.c_regclass | c_regclass = pg_class | not expressible | no filter field for the column |
| eq:ty_system.c_regcollation | c_regcollation = "default" | not expressible | no field for column c_regcollation |
| eq:ty_system.c_regconfig | c_regconfig = english | not expressible | no filter field for the column |
| eq:ty_system.c_regdictionary | c_regdictionary = simple | not expressible | no filter field for the column |
| eq:ty_system.c_regnamespace | c_regnamespace = pg_catalog | not expressible | no filter field for the column |
| eq:ty_system.c_regoper | c_regoper = \|\|/ | not expressible | no filter field for the column |
| eq:ty_system.c_regoperator | c_regoperator = +(integer,integer) | not expressible | no filter field for the column |
| eq:ty_system.c_regproc | c_regproc = now | not expressible | no filter field for the column |
| eq:ty_system.c_regprocedure | c_regprocedure = now() | not expressible | no filter field for the column |
| eq:ty_system.c_regrole | c_regrole = provisa | not expressible | no filter field for the column |
| eq:ty_system.c_regtype | c_regtype = integer | not expressible | no filter field for the column |
| eq:ty_enum.c_enum | c_enum = sad | not expressible | no field for column c_enum |
| eq:ty_composite.c_pair | c_pair = (1,x) | not expressible | no filter field for the column |
| eq:ty_composite.c_nest | c_nest = ("(1,x)","{a,""b,c""}","2020-01-01 22:0… | not expressible | no filter field for the column |
| eq:ty_domain.c_posint | c_posint = 2147483647 | not expressible | no filter field for the column |
| eq:ty_domain.c_code | c_code = ABC | not expressible | no filter field for the column |
| eq:ty_domain.c_price | c_price = 12.30 | not expressible | no filter field for the column |
| eq:ty_domain.c_instant | c_instant = 2020-01-01 22:04:05.123456-05 | not expressible | no filter field for the column |
| eq:ty_domain.c_doc | c_doc = {"a": null, "b": 1} | not expressible | no filter field for the column |
| eq:ty_array.c_int4_arr | c_int4_arr = {} | not expressible | no query field for table ty_array |
| eq:ty_array.c_int8_arr | c_int8_arr = {9007199254740993,-9223372036854775808} | not expressible | no query field for table ty_array |
| eq:ty_array.c_text_arr | c_text_arr = {} | not expressible | no query field for table ty_array |
| eq:ty_array.c_timestamptz_arr | c_timestamptz_arr = {} | not expressible | no query field for table ty_array |
| eq:ty_array.c_timestamp_arr | c_timestamp_arr = {"2020-01-02 03:04:05.123456",infinity,… | not expressible | no query field for table ty_array |
| eq:ty_array.c_date_arr | c_date_arr = {2024-02-29,infinity,"0044-03-15 BC",NU… | not expressible | no query field for table ty_array |
| eq:ty_array.c_jsonb_arr | c_jsonb_arr = {} | not expressible | no query field for table ty_array |
| eq:ty_array.c_json_arr | c_json_arr = {"{\\"b\\":1,\\"a\\":2}","null",NULL} | not expressible | no query field for table ty_array |
| eq:ty_array.c_numeric_arr | c_numeric_arr = {1.10,NaN,Infinity,12345678901234567890… | not expressible | no query field for table ty_array |
| eq:ty_array.c_float8_arr | c_float8_arr = {NaN,Infinity,-Infinity,0.1,NULL} | not expressible | no query field for table ty_array |
| eq:ty_array.c_enum_arr | c_enum_arr = {} | not expressible | no query field for table ty_array |
| eq:ty_array.c_bool_arr | c_bool_arr = {t,f,NULL} | not expressible | no query field for table ty_array |
| eq:ty_array.c_bytea_arr | c_bytea_arr = {"\\\\xdead","\\\\x",NULL} | not expressible | no query field for table ty_array |
| eq:ty_array.c_uuid_arr | c_uuid_arr = {a0eebc99-9c0b-4ef8-bb6d-6bb9bd380a11,N… | not expressible | no query field for table ty_array |
| eq:ty_array.c_interval_arr | c_interval_arr = {"1 year 2 mons 3 days 04:05:06.123456"… | not expressible | no query field for table ty_array |
| eq:ty_array.c_inet_arr | c_inet_arr = {192.168.1.5/24,::1,NULL} | not expressible | no query field for table ty_array |
| eq:ty_array.c_pair_arr | c_pair_arr = {"(1,x)","(,\\"a,b\\")",NULL} | not expressible | no query field for table ty_array |
| eq:ty_array.c_range_arr | c_range_arr = {"[1,3)",empty,NULL} | not expressible | no query field for table ty_array |

##### Each type's own operators: 0 exact, 0 wrong rows, 19 not expressible

| case | filter | grade | detail |
|---|---|---|---|
| jsonb_contains | c_jsonb @> '{"a":1}' | not expressible | no such operator; the filter offers: no filter field for the column |
| jsonb_contained_by | c_jsonb <@ '{"a":1,"b":2,"c":3}' | not expressible | no such operator; the filter offers: no filter field for the column |
| jsonb_has_key | c_jsonb ? 'a' | not expressible | no such operator; the filter offers: no filter field for the column |
| jsonb_has_any_key | c_jsonb ?\| ARRAY['k','b'] | not expressible | no such operator; the filter offers: no filter field for the column |
| jsonb_has_all_keys | c_jsonb ?& ARRAY['a','b'] | not expressible | no such operator; the filter offers: no filter field for the column |
| jsonb_path_exists | c_jsonb @? '$.a.b[*] ? (@ == 2)' | not expressible | no such operator; the filter offers: no filter field for the column |
| array_contains | c_int4_arr @> ARRAY[1] | not expressible | no query field for table ty_array |
| array_overlaps | c_int4_arr && ARRAY[3,9] | not expressible | no query field for table ty_array |
| array_contained_by | c_int4_arr <@ ARRAY[1,2,3,4] | not expressible | no query field for table ty_array |
| array_element_equals | 'b' = ANY(c_text_arr) | not expressible | no query field for table ty_array |
| range_overlaps | c_int4range && '[8,12)' | not expressible | no such operator; the filter offers: no filter field for the column |
| range_contains_element | c_int4range @> 9 | not expressible | no such operator; the filter offers: no filter field for the column |
| range_adjacent | c_int4range -\|- '[10,12)' | not expressible | no such operator; the filter offers: no filter field for the column |
| fulltext_match | c_tsvector @@ 'fat & rat' | not expressible | no such operator; the filter offers: no field for the column |
| inet_contained_in_net | c_inet <<= '10.0.0.0/8' | not expressible | no such operator; the filter offers: no filter field for the column |
| cidr_contains_host | c_cidr >>= '192.168.100.200' | not expressible | no such operator; the filter offers: no filter field for the column |
| interval_greater_than | c_interval > '1 day' | not expressible | no such operator; the filter offers: no filter field for the column |
