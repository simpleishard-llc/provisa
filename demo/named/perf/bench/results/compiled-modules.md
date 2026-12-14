# Compiling Provisa's own modules with mypyc: what each one gains

Requirements REQ-2404 and REQ-2403. Internal analysis. One section per module tried. A module joins `PROVISA_COMPILED` in `scripts/build_sqlglot_compiled.py` only if its results are identical and a new statement gets faster by more than the run-to-run spread.

| Module | Date | Change in the module | Change in a new statement | Kept |
|---|---|---|---|---|
| `provisa/compiler/sql_validator.py` | 2026-12-13 | 3 to 4% faster | none measurable | no |

## `sql_validator.py` (2026-12-13)

Three builds of the same source, main at `6f1ccb6137`:

- **Python**: nothing compiled.
- **Without**: today's compiled build, sqlglot 30.29.0 with `sqlglot_nodes` and `sqlglot_ext`.
- **With**: the same build plus `sql_validator`.

### A new statement on a live server

Three servers side by side (one worker, DuckDB engine, direct path to one PostgreSQL 16, TLC trips). Each statement went to all three, one after another, in rotated order. All the answers were byte-identical.

| p50 ms | Python | Without | With |
|---|---|---|---|
| New SQL statement, mean of 12 (six forms, two roles, 60 statements each) | 41.2 | 33.5 | 33.3 |
| The same statement repeated | 8.9 | 8.8 | 8.8 |
| First-compile stream, flat (85 GraphQL shapes) | 24.1 | 22.2 | 21.3 |
| First-compile stream, nested (515 GraphQL shapes) | 54.9 | 43.3 | 43.7 |

Form by form, the paired difference between With and Without runs from -1.4 ms to +1.6 ms with no common sign: 7 of the 12 are faster and 5 slower. The module's expected gain, 0.04 to 0.08 ms, is far below that.

### In process

Twelve rounds, the three builds in rotated order, one pinned core. Medians over the rounds, means over the two roles.

| ms | `validate_sql`: Python | Without | With | With - Without, paired (quartiles) | Governing: Python | Without | With |
|---|---|---|---|---|---|---|---|
| flat | 1.63 | 1.13 | 1.09 | -0.03 (-0.05, -0.01) | 6.23 | 4.37 | 4.43 |
| filter | 1.86 | 1.37 | 1.33 | -0.04 (-0.06, +0.02) | 6.36 | 4.53 | 4.54 |
| join | 2.26 | 1.61 | 1.56 | -0.06 (-0.10, -0.03) | 8.36 | 5.80 | 5.76 |
| three_level | 3.37 | 2.32 | 2.25 | -0.08 (-0.13, -0.02) | 12.02 | 8.03 | 8.01 |
| aggregate | 1.83 | 1.29 | 1.26 | -0.05 (-0.06, 0.00) | 6.66 | 4.59 | 4.61 |
| cte_window | 3.22 | 2.19 | 2.13 | -0.05 (-0.11, 0.00) | 9.59 | 6.29 | 6.37 |
| mean | 2.36 | 1.66 | 1.61 | -0.06 (-0.08, -0.02) | 8.20 | 5.59 | 5.63 |

"Governing" is the whole access stage of a statement never seen, and `validate_sql` is about 30% of it. On the live server `validate_sql` is about 5% of a new statement.

Timing the compiled module against its own source as Python in one process removes the difference between processes. It gives 3 to 4% on every form, 40 to 70 microseconds a statement.

### Why so little

- Compiling sqlglot had already taken most of what there was: `validate_sql` fell 30%, from 2.36 to 1.66 ms, with no line of it compiled.
- cProfile puts 43% of the remaining time in the module's own functions, but they mostly walk trees through sqlglot's generators, call `isinstance` and look up dictionaries. Those cost the same from C. The most any of its functions gained was 7%.
- The rest is in `join_guard.py` (12%), `copy.deepcopy` (12%) and `stage2.py` (4%), which stay Python.

The larger saving for this module is in calling less: fewer walks of the same tree and fewer copies.

### Were the results identical

Yes, for what was compared: 20,016 seeded statements judged by all three builds, with no difference. The statements covered V001, V002, V003, V005, V006 and V007 refusals (915 or more of each), 3,388 errors and 1,042 accepted statements. The hash seed and the join guard's node numbers were fixed, because which table pairs a V002 refusal names otherwise depends on memory addresses in every build. A statement counts as the same when every violation has the same code, text and tables, or the same error is raised. The generated model has hidden and masked columns, a public table, a junction, composite and JSON keys and registered joins, and contexts are read-only as the product keeps them.

Not run, since the gain had already failed: the whole unit suite on the compiled build and the SQL goldens.

### What mypyc changed without a build error

Each of these builds cleanly. The first two were met when the module ran; the third follows from how mypyc calls a module's own functions, and those two tests were not run on the compiled build.

- **A type that is not true becomes a refusal.** Compiled code checks every concrete type it is told (`dict`, `list`, `frozenset`). `GovernanceContext` declares `dict` fields, but the contexts the product keeps are `MappingProxyType`, so every statement on the live server failed with `TypeError: dict object expected; got mappingproxy`. A test using plain dictionaries passed. Abstract types (`Mapping`, `Sequence`, `Collection`) are not checked.
- **A dataclass field's type is looked up at import.** A name imported only under `TYPE_CHECKING` raises `KeyError` when the module loads.
- **A patched name is not seen by the module's own callers.** Two tests patch `_violations` and `view_command_reads`, which compiled functions call directly. Patching a name the module takes from a Python module still works, as does patching `validate_sql` for callers outside.

These stopped the build:

- A class based on a builtin exception needs `@mypyc_attr(native_class=False)`. `GovernanceRefused` also has a Python subclass, which a native class does not allow.
- A class based on `module.Name` fails in the C compiler. Import the name itself.
- A variable used for two types in one function is a mypy error.

### For the next module

1. Profile by a function's own time, not by the share of the stage. A module that mostly calls sqlglot gains little.
2. Time the compiled module against its source loaded as Python in one process first. It takes a minute and shows a gain of 3% clearly.
3. Run a live server before the generated comparison. It found in one request what 5,000 generated statements had not.
4. `validate_sql`, `join_guard.py` and `stage2.py` call each other, so calls between them become direct only if they are compiled together. That was not measured.

### Setup

A 16-core Linux VM shared with other jobs, load 2.5 to 9 during the in-process rounds and about 5 during the live run. Python 3.12.16, mypy 2.4.1. Each live server's loaded libraries were read from `/proc/<pid>/maps` to confirm its build.
