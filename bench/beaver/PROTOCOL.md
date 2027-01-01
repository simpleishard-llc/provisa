# BEAVER trial protocol

This trial measures how much Provisa's model of a database helps an AI agent write correct SQL. These rules were
written on 2026-12-28, before any result existed. A change after the first scored run is listed at the end with its
reason.

## What is compared

Every arm runs BEAVER's own Claude Code method at setting 0, which gives no hints. The code is `beaverbench/beaver` at
`81a2a88` with `claudecode-provisa.patch`. All arms share the AI model, the prompt, the retrieved tables, the
30-query limit, the turn limit and the time limit. The patch raises the turn limit from 40 to 70 for every arm.
It also caps one question at $1.00 of AI spending, plus $0.25 when the agent is asked once more for an answer.

| Arm | What the agent also has |
| --- | --- |
| **raw** | Nothing |
| **derived** | Provisa's lookup tools over a model built with no AI and no hand edits |
| **assisted** | The same build, with AI also proposing joins and drafting definitions, accepted in bulk, unread |

The main comparison is **raw** against **derived**. Provisa has no pre-built ontology: it creates one from the data
by fixed rules, and this arm tests that.

An agent sees a glossary term only when it has a definition and leads to an approved term. The derived arm has
neither, so its agent sees tables, columns, keys and joins, and no terms. The assisted arm adds the terms.

In both Provisa arms, `search_catalog` ranks tables with the embedding model that every Provisa install registers. It
runs on the same machine with no key, and it plays no part in building the model.

BEAVER's databases are reported to declare no foreign keys. With none declared, the derived arm finds joins by key
value overlap alone: Provisa compares the values of every pair of comparable columns between two tables. Its weak
spot is numeric ids. Two unrelated columns numbered 1 to N overlap by coincidence, and Provisa marks such pairs as a
likely coincidence. AI can tell them apart by what the columns mean, and the assisted arm measures what that adds.

## How the model is built

1. Register every table of the database with the names the source uses, so the agent's SQL runs on MySQL unchanged.
2. Read the keys the source declares.
3. Run relationship discovery with **Foreign keys**, **Key names** and **Key value overlap**, and no AI model. For the
   assisted arm, also choose **Semantics**, which asks the AI model. Accept each proposal by the rule below.
4. For the assisted arm only, run **Definitions**, then approve every defined draft.

The rule is the discover dialog's own for a proposal that starts selected: its values passed the check, it scores at
the default threshold or above, and it is not a likely coincidence. There is one difference. The dialog never starts a
join selected when only its values support it, and leaves it for a person to tick. The build accepts it, in both arms,
because with no declared keys and no AI those joins are all there is.

Each build records the keys the source declares, how many joins were found and accepted, and how long it took.

The build reads the database and nothing else. It never reads `beaver-query`, which holds the answers, join keys
and column mappings.

## Questions

`pick_questions.py` takes 25 questions from each of `dw`, `dw_real`, `nova` and `neutron` by a fixed seed. It leaves
out a question whose gold query fails or returns nothing, because BEAVER's scorer would count a failed answer to it as
right. Smoke runs use five other questions from each dataset.

## Scoring

BEAVER's `evaluate_ex_acc.py` scores each arm, unchanged. An answer that is missing, fails or times out is wrong. A
question stopped by an AI provider error is run again, in every arm alike.

`compare_arms.py` counts the questions only one arm got right. A **clear improvement** is a gain of at least 10
points with p below 0.05. Anything less is reported as no clear difference.

## What it does not show

The agent writes and runs its SQL directly on MySQL. The trial tests Provisa's model as context. It does not test
Provisa's compiler, joins across sources or access rules.

## Changes

None.
